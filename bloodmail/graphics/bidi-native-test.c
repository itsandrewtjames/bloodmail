#include "text_linux.c"
#include <assert.h>

static uint32_t glyph_at(UiText *t, uint32_t n, uint32_t byte) {
    for (uint32_t i=0;i<n;i++) if (t->shaped[i].cluster==byte) return i;
    assert(!"missing logical UTF-8 cluster");
    return 0;
}

static uint32_t shape_test(UiText *t, SizedFont *f, SizedFont *fb, const char *text, FriBidiParType expected) {
    float width=0;
    FriBidiParType base=FRIBIDI_PAR_ON;
    uint32_t n=shape_dir(t,f,fb,(const uint8_t *)text,(uint32_t)strlen(text),14*16,base,&base,&width);
    assert(base==expected && n && width>0);
    for (uint32_t i=0;i<n;i++) {
        assert(t->shaped[i].cluster<strlen(text));
        assert(((unsigned char)text[t->shaped[i].cluster]&0xc0)!=0x80);
        assert(t->shaped[i].gid && t->shaped[i].font);
    }
    return n;
}

int main(void) {
    UiText *t=ui_text_create(1.0f);
    assert(t);
    SizedFont *f=get_font(t,0,14*16), *fb=get_font(t,FALLBACK_SLOT,14*16);
    assert(f && fb);
    if (t->emoji.set) {
        uint32_t count=shape_test(t,f,fb,"A📆",FRIBIDI_PAR_LTR);
        Shaped cal=t->shaped[glyph_at(t,count,1)];
        const GlyphEntry *entry=raster(t,cal.font,cal.gid,0);
        assert(entry && entry->w && entry->h && entry->w<=20 && cal.adv<=20);
    }
    const char *he="אבג Alex 123";
    uint32_t n=shape_test(t,f,fb,he,FRIBIDI_PAR_RTL);
    assert(glyph_at(t,n,7)<glyph_at(t,n,8) && glyph_at(t,n,8)<glyph_at(t,n,9));
    assert(glyph_at(t,n,12)<glyph_at(t,n,13) && glyph_at(t,n,13)<glyph_at(t,n,14));
    assert(glyph_at(t,n,4)<glyph_at(t,n,2) && glyph_at(t,n,2)<glyph_at(t,n,0));
    SizedFont *ar=get_font(t,ARABIC_SLOT,14*16);
    assert(ar);
    n=shape_test(t,ar,fb,"مرحبا Alex 123",FRIBIDI_PAR_RTL);
    assert(glyph_at(t,n,11)<glyph_at(t,n,12) && glyph_at(t,n,12)<glyph_at(t,n,13));
    assert(glyph_at(t,n,16)<glyph_at(t,n,17) && glyph_at(t,n,17)<glyph_at(t,n,18));
    assert(glyph_at(t,n,8)<glyph_at(t,n,0));
    const char *brackets="السعر (USD 42.50)";
    n=shape_test(t,ar,fb,brackets,FRIBIDI_PAR_RTL);
    uint32_t open=glyph_at(t,n,11), close=glyph_at(t,n,21);
    assert(close<open);
    Shaped a=t->shaped[open], b=t->shaped[close];
    assert(a.gid==FT_Get_Char_Index(a.font->ft,')'));
    assert(b.gid==FT_Get_Char_Index(b.font->ft,'('));
    assert(glyph_at(t,n,12)<glyph_at(t,n,13) && glyph_at(t,n,13)<glyph_at(t,n,14));
    n=shape_test(t,f,fb,"Flight BA 347 אל תל אביב at 12:45",FRIBIDI_PAR_LTR);
    assert(glyph_at(t,n,0)<glyph_at(t,n,1));
    assert(glyph_at(t,n,30)<glyph_at(t,n,28));
    assert(glyph_at(t,n,36)<glyph_at(t,n,37));
    GlyphInst glyphs[256];
    Emit em={.out=glyphs,.cap=256};
    TextRun tr={.rect={0,0,80,200},.size_milli=14*16};
    const char *wrapped="אבג Alex 123 אבג Alex 123 אבג Alex 123";
    emit_wrapped(t,&em,f,fb,(const uint8_t *)wrapped,strlen(wrapped),&tr);
    assert(em.n>12 && em.n<256);
    ui_text_destroy(t);
    puts("Mixed-direction shaping, mirroring, fallback, and wrapping passed.");
    return 0;
}
