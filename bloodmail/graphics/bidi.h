#ifndef BLOODMAIL_BIDI_H
#define BLOODMAIL_BIDI_H
#include <fribidi.h>
#include <hb.h>
#include <fontconfig/fontconfig.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define BLOOD_BIDI_MAX 16384u

typedef struct {
    uint32_t start, end;
    FriBidiLevel level;
    hb_script_t script;
} BloodBidiRun;

typedef struct {
    BloodBidiRun single, *runs;
    uint32_t count;
    FriBidiParType base;
} BloodBidiPlan;

static uint32_t blood_bidi_decode(const uint8_t *s, uint32_t n, uint32_t *at) {
    uint32_t i=*at, c=s[i++], need=0, min=0;
    if (c<0x80) { *at=i; return c; }
    if (c>=0xc2 && c<=0xdf) {c&=31;need=1;min=0x80;}
    else if (c>=0xe0 && c<=0xef) {c&=15;need=2;min=0x800;}
    else if (c>=0xf0 && c<=0xf4) {c&=7;need=3;min=0x10000;}
    else {*at=i;return 0xfffd;}
    if (need>n-i) {*at=i;return 0xfffd;}
    for (uint32_t j=0;j<need;j++) {
        if ((s[i+j]&0xc0)!=0x80) {*at=i;return 0xfffd;}
        c=(c<<6)|(s[i+j]&63);
    }
    if (c<min || c>0x10ffff || (c>=0xd800 && c<=0xdfff)) {*at=i;return 0xfffd;}
    *at=i+need;return c;
}

static int blood_bidi_strong_script(hb_script_t s) {
    return s!=HB_SCRIPT_COMMON && s!=HB_SCRIPT_INHERITED && s!=HB_SCRIPT_UNKNOWN;
}

static void blood_bidi_free(BloodBidiPlan *p) {
    if (p->runs && p->runs!=&p->single) free(p->runs);
    p->runs=NULL;p->count=0;
}

/* Runs are returned in visual order. Byte ranges remain in logical UTF-8. */
static int blood_bidi_plan(const uint8_t *s, uint32_t len, FriBidiParType base, BloodBidiPlan *p) {
    memset(p,0,sizeof(*p));p->base=base;
    if (!s || !len || len>BLOOD_BIDI_MAX) return 0;
    int ascii=1;
    for (uint32_t i=0;i<len;i++) if (s[i]<32 || s[i]>=127) {ascii=0;break;}
    if (ascii && base!=FRIBIDI_PAR_RTL) {
        p->base=FRIBIDI_PAR_LTR;
        p->single=(BloodBidiRun){0,len,0,HB_SCRIPT_LATIN};
        p->runs=&p->single;p->count=1;return 1;
    }
    FriBidiChar *chars=calloc(len,sizeof(*chars));
    FriBidiCharType *types=calloc(len,sizeof(*types));
    FriBidiBracketType *brackets=calloc(len,sizeof(*brackets));
    FriBidiLevel *levels=calloc(len,sizeof(*levels));
    uint32_t *offset=calloc((size_t)len+1,sizeof(*offset));
    hb_script_t *scripts=calloc(len,sizeof(*scripts));
    p->runs=calloc(len,sizeof(*p->runs));
    if (!chars || !types || !brackets || !levels || !offset || !scripts || !p->runs) goto fail;
    uint32_t n=0,at=0;
    while (at<len) {
        offset[n]=at;
        chars[n]=blood_bidi_decode(s,len,&at);
        scripts[n]=hb_unicode_script(hb_unicode_funcs_get_default(),chars[n]);
        n++;
    }
    offset[n]=len;
    fribidi_get_bidi_types(chars,(FriBidiStrIndex)n,types);
    fribidi_get_bracket_types(chars,(FriBidiStrIndex)n,types,brackets);
    if (!fribidi_get_par_embedding_levels_ex(types,brackets,(FriBidiStrIndex)n,&p->base,levels)) goto fail;
    if (!fribidi_reorder_line(0,types,(FriBidiStrIndex)n,0,p->base,levels,NULL,NULL)) goto fail;
    for (uint32_t i=0;i<n;) {
        uint32_t end=i+1;
        while (end<n && levels[end]==levels[i]) end++;
        hb_script_t current=HB_SCRIPT_UNKNOWN;
        for (uint32_t j=i;j<end;j++) if (blood_bidi_strong_script(scripts[j])) {current=scripts[j];break;}
        if (current==HB_SCRIPT_UNKNOWN) current=HB_SCRIPT_LATIN;
        uint32_t first=i;
        for (uint32_t j=i;j<end;j++) {
            if (blood_bidi_strong_script(scripts[j]) && scripts[j]!=current) {
                p->runs[p->count++]=(BloodBidiRun){offset[first],offset[j],levels[i],current};
                first=j;current=scripts[j];
            }
        }
        p->runs[p->count++]=(BloodBidiRun){offset[first],offset[end],levels[i],current};
        i=end;
    }
    FriBidiLevel highest=0,lowest=127;
    for (uint32_t i=0;i<p->count;i++) {
        FriBidiLevel l=p->runs[i].level;
        if (l>highest) highest=l;
        if ((l&1) && l<lowest) lowest=l;
    }
    for (int level=highest;level>=lowest;level--) {
        uint32_t i=0;
        while (i<p->count) {
            if (p->runs[i].level<level) {i++;continue;}
            uint32_t j=i+1;
            while (j<p->count && p->runs[j].level>=level) j++;
            for (uint32_t a=i,b=j-1;a<b;a++,b--) {
                BloodBidiRun tmp=p->runs[a];p->runs[a]=p->runs[b];p->runs[b]=tmp;
            }
            i=j;
        }
    }
    free(chars);free(types);free(brackets);free(levels);free(offset);free(scripts);
    return 1;
fail:
    free(chars);free(types);free(brackets);free(levels);free(offset);free(scripts);
    blood_bidi_free(p);return 0;
}

static void blood_bidi_buffer(hb_buffer_t *buf, const uint8_t *s, uint32_t len, BloodBidiRun run) {
    hb_buffer_reset(buf);
    hb_buffer_add_utf8(buf,(const char *)s,(int)len,(unsigned)run.start,(int)(run.end-run.start));
    hb_buffer_set_direction(buf,(run.level&1) ? HB_DIRECTION_RTL : HB_DIRECTION_LTR);
    hb_buffer_set_script(buf,run.script);
    hb_buffer_guess_segment_properties(buf);
}

static uint32_t blood_bidi_mirror(uint32_t ch, FriBidiLevel level) {
    return (level&1) ? hb_unicode_mirroring(hb_unicode_funcs_get_default(),ch) : ch;
}

static uint32_t blood_bidi_script_char(const uint8_t *s, BloodBidiRun run) {
    uint32_t at=run.start;
    while (at<run.end) {
        uint32_t c=blood_bidi_decode(s,run.end,&at);
        if (hb_unicode_script(hb_unicode_funcs_get_default(),c)==run.script) return c;
    }
    return 0;
}

/* Resolve only the two scripts the general CJK fallback often lacks. */
static int blood_bidi_font(hb_script_t script, char *path, size_t cap, int *index) {
    FcChar32 ch=script==HB_SCRIPT_HEBREW ? 0x05d0 : script==HB_SCRIPT_ARABIC ? 0x0627 : 0;
    if (!ch) return 0;
    FcCharSet *cs=FcCharSetCreate();
    FcPattern *pat=FcPatternCreate();
    if (!cs || !pat) {if(cs)FcCharSetDestroy(cs);if(pat)FcPatternDestroy(pat);return 0;}
    FcCharSetAddChar(cs,ch);
    FcPatternAddCharSet(pat,FC_CHARSET,cs);
    FcPatternAddInteger(pat,FC_WEIGHT,FC_WEIGHT_REGULAR);
    FcConfigSubstitute(NULL,pat,FcMatchPattern);FcDefaultSubstitute(pat);
    FcResult result=FcResultNoMatch;
    FcPattern *match=FcFontMatch(NULL,pat,&result);
    FcChar8 *file=NULL;FcCharSet *covered=NULL;
    int ix=0,ok=0;
    if (match && FcPatternGetString(match,FC_FILE,0,&file)==FcResultMatch && file &&
        FcPatternGetCharSet(match,FC_CHARSET,0,&covered)==FcResultMatch && covered && FcCharSetHasChar(covered,ch) &&
        strlen((const char *)file)<cap) {
        strcpy(path,(const char *)file);
        if (FcPatternGetInteger(match,FC_INDEX,0,&ix)!=FcResultMatch) ix=0;
        *index=ix;ok=1;
    }
    if (match) FcPatternDestroy(match);
    FcPatternDestroy(pat);FcCharSetDestroy(cs);
    return ok;
}
#endif
