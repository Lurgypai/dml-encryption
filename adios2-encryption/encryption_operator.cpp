#include "encryption_config.hpp"

#include <adios2/plugin/PluginOperatorInterface.h>

#include <algorithm>
#include <cstdlib>
#include <limits>
#include <memory>
#include <optional>
#include <string>
#include <unistd.h>

namespace
{

// Four magic bytes followed by the version, suite ID, and backend ID.
constexpr std::array<unsigned char, 4> Magic = {'D', 'M', 'L', 'E'};
constexpr unsigned char Version = 2;
constexpr size_t HeaderSize = 7;

template <typename Entry, size_t NumEntries>
const Entry &FindByName(const std::array<Entry, NumEntries> &entries, std::string_view name)
{
    for (const auto &entry : entries)
    {
        if (entry.name == name)
            return entry;
    }
    dml::Fail("unknown configuration name " + std::string(name));
}

template <typename Entry, size_t NumEntries>
const Entry &FindById(const std::array<Entry, NumEntries> &entries, unsigned char id)
{
    for (const auto &entry : entries)
    {
        if (entry.id == id)
            return entry;
    }
    dml::Fail("unknown configuration identifier in block header");
}

std::string_view Parameter(const adios2::Params &params, const char *name,
                           std::string_view fallback)
{
    const auto it = params.find(name);
    return it == params.end() ? fallback : std::string_view(it->second);
}

size_t CheckedProduct(size_t left, size_t right)
{
    if (right != 0 && left > std::numeric_limits<size_t>::max() / right)
        dml::Fail("block byte count overflow");
    return left * right;
}

struct Configuration
{
    const dml::Suite &suite;
    const dml::Backend &backend;
    enc_suite_info info;
};

Configuration Query(const dml::Suite &suite, const dml::Backend &backend)
{
    enc_suite_info info{};
    if (enc_query_suite(backend.value, suite.value, &info) != ENC_OK)
        dml::Fail(std::string(backend.name) + " does not provide " + std::string(suite.name));
    if (info.tag_size == 0)
    {
        const char *allowed = std::getenv(dml::CompatibilityEnvironment);
        if (allowed == nullptr || allowed != suite.name)
            dml::Fail("compatibility mode requires " + std::string(dml::CompatibilityEnvironment) +
                      "=" + std::string(suite.name));
    }
    return {suite, backend, info};
}

size_t Overhead(const Configuration &config)
{
    return HeaderSize + config.info.nonce_size + config.info.tag_size;
}

size_t EncodedSize(size_t size, const Configuration &config)
{
    if (size == 0)
        dml::Fail("empty blocks are unsupported");
    const auto overhead = Overhead(config);
    if (size > std::numeric_limits<size_t>::max() - overhead)
        dml::Fail("encoded block size overflow");
    return size + overhead;
}

int HexDigit(char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    dml::Fail("DML_ENC_KEY must contain 64 hexadecimal digits");
}

struct Key
{
    std::array<unsigned char, 32> bytes{};

    ~Key()
    {
        volatile unsigned char *data = bytes.data();
        for (size_t i = 0; i < bytes.size(); ++i)
            data[i] = 0;
    }
};

Key ReadKey()
{
    const char *encoded = std::getenv(dml::KeyEnvironment);
    if (encoded == nullptr)
        dml::Fail("DML_ENC_KEY is required");

    Key key;
    const std::string_view hex(encoded);
    if (hex.size() != 2 * key.bytes.size())
        dml::Fail("DML_ENC_KEY must contain 64 hexadecimal digits");
    for (size_t i = 0; i < key.bytes.size(); ++i)
        key.bytes[i] = static_cast<unsigned char>(16 * HexDigit(hex[2 * i]) + HexDigit(hex[2 * i + 1]));
    return key;
}

using Context = std::unique_ptr<enc_ctx, decltype(&enc_ctx_destroy)>;

class EncryptionOperator final : public adios2::plugin::PluginOperatorInterface
{
public:
    explicit EncryptionOperator(const adios2::Params &params) : PluginOperatorInterface(params) {}

    bool IsDataTypeValid(adios2::DataType type) const override
    {
        return adios2::GetDataTypeSize(type) != 0;
    }

    size_t GetEstimatedSize(size_t elements, size_t elementSize, size_t, const size_t *) const override
    {
        return EncodedSize(CheckedProduct(elements, elementSize), WriterConfiguration());
    }

    size_t Operate(const char *input, const adios2::Dims &, const adios2::Dims &count,
                   adios2::DataType type, char *output) override
    {
        const auto &config = WriterConfiguration();
        size_t size = adios2::GetDataTypeSize(type);
        for (const size_t extent : count)
            size = CheckedProduct(size, extent);
        const auto encodedSize = EncodedSize(size, config);
        const auto context = OpenContext(config);

        auto *header = reinterpret_cast<unsigned char *>(output);
        std::copy(Magic.begin(), Magic.end(), header);
        header[4] = Version;
        header[5] = config.suite.id;
        header[6] = config.backend.id;
        auto *nonce = header + HeaderSize;
        auto *ciphertext = nonce + config.info.nonce_size;
        if (getentropy(nonce, config.info.nonce_size) != 0)
            dml::Fail("could not generate a nonce");

        const auto status = config.info.tag_size == 0
                                ? enc_ctx_encrypt(context.get(), nonce, config.info.nonce_size,
                                                  input, size, ciphertext, size)
                                : enc_ctx_seal(context.get(), nonce, config.info.nonce_size,
                                               header, HeaderSize, input, size, ciphertext, size,
                                               ciphertext + size, config.info.tag_size);
        if (status != ENC_OK)
            dml::Fail("encryption failed (enc_wrapper status " + std::to_string(status) + ")");
        return encodedSize;
    }

    size_t InverseOperate(const char *input, size_t encodedSize, char *output) override
    {
        const auto *header = reinterpret_cast<const unsigned char *>(input);
        if (encodedSize < HeaderSize || !std::equal(Magic.begin(), Magic.end(), header) ||
            header[4] != Version)
            dml::Fail("invalid block header");

        const auto config = Query(FindById(dml::Suites, header[5]),
                                  FindById(dml::Backends, header[6]));
        const auto overhead = Overhead(config);
        // ADIOS2 interprets a zero-length inverse result as an operator bypass.
        if (encodedSize <= overhead)
            dml::Fail("encoded block is too short");
        const size_t size = encodedSize - overhead;

        const auto *nonce = header + HeaderSize;
        const auto *ciphertext = nonce + config.info.nonce_size;
        const auto context = OpenContext(config);
        // BP5 owns output and sizes it from its block metadata. The operator
        // ABI does not pass the capacity. Use with trusted BP5 metadata only.
        const auto status = config.info.tag_size == 0
                                ? enc_ctx_decrypt(context.get(), nonce, config.info.nonce_size,
                                                  ciphertext, size, output, size)
                                : enc_ctx_open(context.get(), nonce, config.info.nonce_size,
                                               header, HeaderSize, ciphertext, size,
                                               ciphertext + size, config.info.tag_size, output,
                                               size);
        if (status == ENC_ERR_AUTHENTICATION)
            dml::Fail("authentication failed");
        if (status != ENC_OK)
            dml::Fail("decryption failed (enc_wrapper status " + std::to_string(status) + ")");
        return size;
    }

private:
    const Configuration &WriterConfiguration() const
    {
        if (!m_WriterConfig)
            m_WriterConfig.emplace(
                Query(FindByName(dml::Suites, Parameter(m_Parameters, "suite", "aes-256-gcm")),
                      FindByName(dml::Backends, Parameter(m_Parameters, "backend", "gcrypt"))));
        return *m_WriterConfig;
    }

    Context OpenContext(const Configuration &config)
    {
        if (!m_Key)
            m_Key.emplace(ReadKey());

        enc_ctx *context = nullptr;
        const auto &key = m_Key->bytes;
        const auto status =
            enc_ctx_create(config.backend.value, config.suite.value, key.data(), key.size(), &context);
        if (status != ENC_OK)
            dml::Fail("enc_wrapper context creation failed (status " + std::to_string(status) + ")");
        return Context(context, enc_ctx_destroy);
    }

    mutable std::optional<Configuration> m_WriterConfig;
    std::optional<Key> m_Key;
};

} // namespace

extern "C" adios2::plugin::PluginOperatorInterface *OperatorCreate(const adios2::Params &params)
{
    return new EncryptionOperator(params);
}

extern "C" void OperatorDestroy(adios2::plugin::PluginOperatorInterface *plugin)
{
    delete plugin;
}
