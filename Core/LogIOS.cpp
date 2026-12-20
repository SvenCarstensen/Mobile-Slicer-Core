#include "libslic3r/Log.hpp"
#include "libslic3r/Desensitize.hpp"
#include <atomic>
#include <cstdio>
#include <exception>
#include <nlohmann/json.hpp>
#include <os/log.h>
thread_local std::string bs_latest_error;
namespace Slic3r {
static std::atomic<unsigned> verbosity{1};
void set_logging_level(unsigned n) { verbosity = n; }
unsigned get_logging_level() { return verbosity.load(); }
unsigned level_string_to_boost(const std::string& s) {
    const char* names[] = {"fatal", "error", "warning", "info", "debug", "trace"};
    for (unsigned i=0; i<6; ++i) if (s == names[i]) return i;
    return 0;
}
std::string get_string_logging_level(unsigned n) {
    const char* names[] = {"fatal", "error", "warning", "info", "debug", "trace"};
    return names[n < 6 ? n : 1];
}
bool is_log_trivial_valid() { return true; }
void set_log_path_and_level(const std::string&, unsigned n, const LogEncOptions&) { set_logging_level(n); }
void update_log_sink(const LogEncOptions&) {}
void flush_logs() {}
std::string current_exception_message() {
    if (!std::current_exception()) return "no exception";
    try { throw; } catch (const std::exception& e) { return e.what(); } catch (...) { return "unknown exception"; }
}
namespace log_detail {
bool log_enabled(LogLevel l) { return int(l) >= 5 - int(verbosity.load()); }
std::string format_kv(std::string_view k, const std::string& v) {
    return std::string(k) + "=" + Desensitize::mask_by_key(k, v).value_or(v) + " ";
}
void write_json(std::ostream& os, const nlohmann::json& j) { os << Desensitize::json_log(j, -1); }
void write_failed(std::ostream& os) noexcept { try { os << "<not logged>"; } catch (...) {} }
std::string kv_failed(std::string_view k) noexcept { try { return std::string(k)+"=<not logged> "; } catch (...) { return {}; } }
LogStream::LogStream(LogLevel l, const char*, int, const char*) : m_level(l) {}
LogStream::~LogStream() { try { if (int(m_level) >= 4) bs_latest_error = m_buf.str(); os_log(OS_LOG_DEFAULT, "%{private}s", m_buf.str().c_str()); } catch (...) {} }
LogStream& LogStream::operator<<(std::ostream& (*f)(std::ostream&)) { m_buf << f; return *this; }
}
}
