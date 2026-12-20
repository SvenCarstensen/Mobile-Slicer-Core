#import <CoreText/CoreText.h>
#include <sstream>
#include <iomanip>
#include <string>
#include <stdexcept>
std::string bs_text_svg(const std::string& text,double size) {
    CFStringRef str=CFStringCreateWithCString(nullptr,text.c_str(),kCFStringEncodingUTF8);
    if(!str)throw std::runtime_error("Invalid text encoding");
    CTFontRef font=CTFontCreateWithName(CFSTR("Helvetica-Bold"),size,nullptr);
    const void* keys[]={kCTFontAttributeName};const void* vals[]={font};
    CFDictionaryRef attrs=CFDictionaryCreate(nullptr,keys,vals,1,&kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks);
    CFAttributedStringRef attr=CFAttributedStringCreate(nullptr,str,attrs);
    CTLineRef line=CTLineCreateWithAttributedString(attr);
    CGFloat ascent=0,descent=0,leading=0;double width=CTLineGetTypographicBounds(line,&ascent,&descent,&leading);
    std::ostringstream result;result<<std::setprecision(9)<<"<svg xmlns=\"http://www.w3.org/2000/svg\" width=\""<<width<<"mm\" height=\""<<ascent+descent<<"mm\" viewBox=\"0 0 "<<width<<' '<<ascent+descent<<"\"><g transform=\"translate(0 "<<ascent<<") scale(1 -1)\">";
    CFArrayRef runs=CTLineGetGlyphRuns(line);
    for(CFIndex r=0;r<CFArrayGetCount(runs);++r) {
        CTRunRef run=(CTRunRef)CFArrayGetValueAtIndex(runs,r);
        CTFontRef runFont=(CTFontRef)CFDictionaryGetValue(CTRunGetAttributes(run),kCTFontAttributeName);
        for(CFIndex i=0;i<CTRunGetGlyphCount(run);++i) {
            CGGlyph glyph;CGPoint position;CTRunGetGlyphs(run,CFRangeMake(i,1),&glyph);CTRunGetPositions(run,CFRangeMake(i,1),&position);
            CGAffineTransform transform=CGAffineTransformMakeTranslation(position.x,position.y);
            CGPathRef path=CTFontCreatePathForGlyph(runFont,glyph,&transform);if(!path)continue;
            std::ostringstream d;d<<std::setprecision(9);
            CGPathApply(path,&d,[](void* context,const CGPathElement* e) {
                auto& s=*static_cast<std::ostringstream*>(context);auto* p=e->points;
                switch(e->type) {
                  case kCGPathElementMoveToPoint:s<<"M"<<p[0].x<<' '<<p[0].y;break;
                  case kCGPathElementAddLineToPoint:s<<"L"<<p[0].x<<' '<<p[0].y;break;
                  case kCGPathElementAddQuadCurveToPoint:s<<"Q"<<p[0].x<<' '<<p[0].y<<' '<<p[1].x<<' '<<p[1].y;break;
                  case kCGPathElementAddCurveToPoint:s<<"C"<<p[0].x<<' '<<p[0].y<<' '<<p[1].x<<' '<<p[1].y<<' '<<p[2].x<<' '<<p[2].y;break;
                  case kCGPathElementCloseSubpath:s<<"Z";break;
                }
            });
            result<<"<path fill=\"#000000\" fill-rule=\"nonzero\" d=\""<<d.str()<<"\"/>";CGPathRelease(path);
        }
    }
    result<<"</g></svg>";CFRelease(line);CFRelease(attr);CFRelease(attrs);CFRelease(font);CFRelease(str);
    return result.str();
}
