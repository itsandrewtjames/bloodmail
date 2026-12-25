// Compare the renderer's visual run order against FriBidi's scalar index map.
// Use spacing characters so shaping cannot merge combining marks or ligatures.
#include "bidi.h"
#include <assert.h>
#include <stdio.h>

static void check(const uint8_t *line, uint32_t bytes, FriBidiParType base) {
    FriBidiChar text[256];
    uint32_t offsets[257], at=0;
    FriBidiStrIndex expected[256], length=0, visual=0;
    while (at<bytes) {
        assert(length<256);
        offsets[length]=at;
        text[length++]=blood_bidi_decode(line,bytes,&at);
    }
    offsets[length]=bytes;
    BloodBidiPlan plan;
    assert(blood_bidi_plan(line,bytes,base,&plan));
    assert(fribidi_log2vis(text,length,&base,NULL,NULL,expected,NULL));
    for (uint32_t i=0;i<plan.count;i++) {
        BloodBidiRun run=plan.runs[i];
        FriBidiStrIndex first=0, end=0;
        while (first<length && offsets[first]<run.start) first++;
        while (end<length && offsets[end]<run.end) end++;
        assert(offsets[first]==run.start && offsets[end]==run.end && first<end);
        for (FriBidiStrIndex j=0;j<end-first;j++) {
            FriBidiStrIndex actual=(run.level&1)?end-j-1:first+j;
            assert(visual<length && actual==expected[visual]);
            visual++;
        }
    }
    assert(visual==length);
    blood_bidi_free(&plan);
}

int main(void) {
    const char *words[]={"Alex","עמית","123","14:30","(USD 42.50)","غدا","一","/"," - ","\xC2\xA0","!"};
    uint32_t seed=37;
    for (unsigned n=0;n<1000;n++) {
        uint8_t line[256];
        uint32_t used=0;
        for (unsigned j=0;j<1+n%16;j++) {
            seed=1664525u*seed+1013904223u;
            const char *word=words[seed%(sizeof(words)/sizeof(words[0]))];
            size_t length=strlen(word);
            assert(used+length<=sizeof(line));
            memcpy(line+used,word,length);
            used+=(uint32_t)length;
        }
        check(line,used,FRIBIDI_PAR_ON);
        check(line,used,FRIBIDI_PAR_LTR);
        check(line,used,FRIBIDI_PAR_RTL);
    }
    puts("3000 mixed-direction line orders passed.");
}
