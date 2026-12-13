#pragma once

#include <array>
#include <stdexcept>
#include <string>
#include <string_view>

extern "C"
{
#include <enc_context.h>
}

namespace dml
{

struct Suite
{
    unsigned char id;
    std::string_view name;
    enc_suite value;
};

struct Backend
{
    unsigned char id;
    std::string_view name;
    enc_library value;
};

inline constexpr std::array<Suite, 4> Suites = {{
    {1, "aes-256-gcm", ENC_SUITE_AES_256_GCM},
    {2, "chacha20-poly1305", ENC_SUITE_CHACHA20_POLY1305},
    {3, "aes-256-cbc", ENC_SUITE_AES_256_CBC},
    {4, "chacha20", ENC_SUITE_CHACHA20},
}};

inline constexpr std::array<Backend, 2> Backends = {{
    {1, "gcrypt", enc_lib_gcrypt},
    {2, "nettle", enc_lib_nettle},
}};

inline constexpr std::string_view PluginName = "dml-adios2-encryption";
inline constexpr std::string_view PluginLibrary = "dml_adios2_encryption";
inline constexpr char KeyEnvironment[] = "DML_ENC_KEY";
inline constexpr char CompatibilityEnvironment[] = "DML_ENC_COMPAT_SUITE";

[[noreturn]] inline void Fail(std::string_view message)
{
    throw std::runtime_error("DML encryption: " + std::string(message));
}

} // namespace dml
