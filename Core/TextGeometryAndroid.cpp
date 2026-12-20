// FreeType glyph outline generator for Android, Linux, and Windows.
#include <ft2build.h>
#include FT_FREETYPE_H
#include FT_OUTLINE_H
#include <boost/nowide/cstdlib.hpp>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iterator>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

std::vector<uint32_t> decode_utf8(const std::string& input) {
    std::vector<uint32_t> out;
    const auto* bytes = reinterpret_cast<const unsigned char*>(input.data());
    const size_t n = input.size();
    size_t i = 0;
    while (i < n) {
        unsigned char c = bytes[i];
        uint32_t cp = 0;
        size_t len = 1;
        if (c < 0x80) {
            cp = c;
            len = 1;
        } else if ((c & 0xE0) == 0xC0 && i + 1 < n && (bytes[i + 1] & 0xC0) == 0x80) {
            cp = ((c & 0x1F) << 6) | (bytes[i + 1] & 0x3F);
            len = 2;
            if (cp < 0x80) throw std::runtime_error("Invalid text encoding");
        } else if ((c & 0xF0) == 0xE0 && i + 2 < n &&
                   (bytes[i + 1] & 0xC0) == 0x80 && (bytes[i + 2] & 0xC0) == 0x80) {
            cp = ((c & 0x0F) << 12) | ((bytes[i + 1] & 0x3F) << 6) | (bytes[i + 2] & 0x3F);
            len = 3;
            if (cp < 0x800) throw std::runtime_error("Invalid text encoding");
        } else if ((c & 0xF8) == 0xF0 && i + 3 < n &&
                   (bytes[i + 1] & 0xC0) == 0x80 && (bytes[i + 2] & 0xC0) == 0x80 &&
                   (bytes[i + 3] & 0xC0) == 0x80) {
            cp = ((c & 0x07) << 18) | ((bytes[i + 1] & 0x3F) << 12) |
                 ((bytes[i + 2] & 0x3F) << 6) | (bytes[i + 3] & 0x3F);
            len = 4;
            if (cp < 0x10000 || cp > 0x10FFFF) throw std::runtime_error("Invalid text encoding");
        } else {
            throw std::runtime_error("Invalid text encoding");
        }
        out.push_back(cp);
        i += len;
    }
    return out;
}

std::filesystem::path find_font_path() {
    if (const char* override_font = boost::nowide::getenv("ORCA_TEXT_FONT"); override_font && *override_font) {
        const auto font = std::filesystem::u8path(override_font);
        std::ifstream f(font, std::ios::binary);
        if (f.good()) return font;
    }
    static const char* const candidates[] = {
#ifdef __ANDROID__
        "/system/fonts/Roboto-Bold.ttf",
        "/system/fonts/RobotoStatic-Bold.ttf",
        "/system/fonts/DroidSans-Bold.ttf",
        "/system/fonts/NotoSans-Bold.ttf",
        "/system/fonts/Roboto-Regular.ttf",
        "/system/fonts/RobotoStatic-Regular.ttf",
        "/system/fonts/DroidSans.ttf",
#elif defined(_WIN32)
        "arialbd.ttf",
        "arial.ttf",
        "segoeuib.ttf",
        "segoeui.ttf",
#else
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
#endif
    };
#ifdef _WIN32
    const char* windows = boost::nowide::getenv("WINDIR");
    const auto directory = windows && *windows ? std::filesystem::u8path(windows) / "Fonts"
                                               : std::filesystem::path();
#endif
    for (const char* path : candidates) {
#ifdef _WIN32
        if (directory.empty()) break;
        const auto font = directory / path;
        std::ifstream f(font, std::ios::binary);
        if (f.good()) return font;
#else
        std::ifstream f(path);
        if (f.good()) return path;
#endif
    }
    throw std::runtime_error("No system font found for text geometry.");
}

struct OutlineContext {
    std::ostringstream* path;
    double offset_x;
    double scale;
    bool open = false;
};

int on_move_to(const FT_Vector* to, void* user) {
    auto* ctx = static_cast<OutlineContext*>(user);
    if (ctx->open) (*ctx->path) << 'Z';
    (*ctx->path) << 'M' << (ctx->offset_x + to->x * ctx->scale) << ' ' << (to->y * ctx->scale);
    ctx->open = true;
    return 0;
}

int on_line_to(const FT_Vector* to, void* user) {
    auto* ctx = static_cast<OutlineContext*>(user);
    (*ctx->path) << 'L' << (ctx->offset_x + to->x * ctx->scale) << ' ' << (to->y * ctx->scale);
    return 0;
}

int on_conic_to(const FT_Vector* ctrl, const FT_Vector* to, void* user) {
    auto* ctx = static_cast<OutlineContext*>(user);
    (*ctx->path) << 'Q' << (ctx->offset_x + ctrl->x * ctx->scale) << ' ' << (ctrl->y * ctx->scale)
                 << ' ' << (ctx->offset_x + to->x * ctx->scale) << ' ' << (to->y * ctx->scale);
    return 0;
}

int on_cubic_to(const FT_Vector* c1, const FT_Vector* c2, const FT_Vector* to, void* user) {
    auto* ctx = static_cast<OutlineContext*>(user);
    (*ctx->path) << 'C' << (ctx->offset_x + c1->x * ctx->scale) << ' ' << (c1->y * ctx->scale)
                 << ' ' << (ctx->offset_x + c2->x * ctx->scale) << ' ' << (c2->y * ctx->scale)
                 << ' ' << (ctx->offset_x + to->x * ctx->scale) << ' ' << (to->y * ctx->scale);
    return 0;
}

}  // namespace

std::string bs_text_svg(const std::string& text, double size) {
    const auto codepoints = decode_utf8(text);
    const auto font_path = find_font_path();

#ifdef _WIN32
    std::ifstream font(font_path, std::ios::binary);
    const std::vector<unsigned char> data((std::istreambuf_iterator<char>(font)), std::istreambuf_iterator<char>());
#endif
    FT_Library ft = nullptr;
    if (FT_Init_FreeType(&ft) != 0) {
        throw std::runtime_error("Could not initialize FreeType.");
    }
    FT_Face face = nullptr;
#ifdef _WIN32
    const auto load_error = FT_New_Memory_Face(ft, data.data(), static_cast<FT_Long>(data.size()), 0, &face);
#else
    const auto load_error = FT_New_Face(ft, font_path.c_str(), 0, &face);
#endif
    if (load_error != 0) {
        FT_Done_FreeType(ft);
        throw std::runtime_error("Could not load font for text geometry.");
    }

    struct Cleanup {
        FT_Face face;
        FT_Library ft;
        ~Cleanup() {
            if (face) FT_Done_Face(face);
            if (ft) FT_Done_FreeType(ft);
        }
    } cleanup{face, ft};

    const double units = face->units_per_EM > 0 ? double(face->units_per_EM) : 1000.0;
    const double scale = size / units;
    const double ascent = face->ascender > 0 ? face->ascender * scale : size;
    const double descent = face->descender < 0 ? -face->descender * scale : 0.0;

    FT_Outline_Funcs funcs{};
    funcs.move_to = on_move_to;
    funcs.line_to = on_line_to;
    funcs.conic_to = on_conic_to;
    funcs.cubic_to = on_cubic_to;

    std::ostringstream paths;
    paths << std::setprecision(9);
    double pen_x = 0.0;
    FT_UInt prev_glyph = 0;
    const bool has_kerning = FT_HAS_KERNING(face) != 0;

    for (uint32_t cp : codepoints) {
        FT_UInt glyph_index = FT_Get_Char_Index(face, cp);
        if (has_kerning && prev_glyph != 0 && glyph_index != 0) {
            FT_Vector delta{};
            if (FT_Get_Kerning(face, prev_glyph, glyph_index, FT_KERNING_UNSCALED, &delta) == 0) {
                pen_x += delta.x * scale;
            }
        }
        if (FT_Load_Glyph(face, glyph_index, FT_LOAD_NO_SCALE | FT_LOAD_NO_BITMAP) == 0 &&
            face->glyph->format == FT_GLYPH_FORMAT_OUTLINE &&
            face->glyph->outline.n_contours > 0) {
            std::ostringstream d;
            d << std::setprecision(9);
            OutlineContext ctx{&d, pen_x, scale, false};
            if (FT_Outline_Decompose(&face->glyph->outline, &funcs, &ctx) == 0) {
                if (ctx.open) d << 'Z';
                const std::string path_data = d.str();
                if (!path_data.empty()) {
                    paths << "<path fill=\"#000000\" fill-rule=\"nonzero\" d=\"" << path_data << "\"/>";
                }
            }
        }
        pen_x += face->glyph->metrics.horiAdvance * scale;
        prev_glyph = glyph_index;
    }

    const double width = std::max(pen_x, 0.1);
    const double height = std::max(ascent + descent, 0.1);
    std::ostringstream result;
    result << std::setprecision(9)
           << "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"" << width << "mm\" height=\""
           << height << "mm\" viewBox=\"0 0 " << width << ' ' << height
           << "\"><g transform=\"translate(0 " << ascent << ") scale(1 -1)\">"
           << paths.str() << "</g></svg>";
    return result.str();
}
