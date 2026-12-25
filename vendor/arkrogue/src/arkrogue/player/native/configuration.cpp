#include "configuration.h"
#include "il2cpp.h"
#include "native_bindings.h"
#include "protocol.h"
#include "bootstrap.h"

#include <shellapi.h>
#include <bcrypt.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <exception>
#include <mutex>
#include <thread>
#include <charconv>
#include <cmath>
#include <cstring>
#include <fstream>
#include <iterator>
#include <limits>
#include <span>
#include <stdexcept>
#include <sstream>
#include <tuple>

namespace ark {
namespace {
using il2cpp::Object;

using ByteRange = std::pair<std::uint64_t, std::uint64_t>;

void CheckHash(NTSTATUS status) {
    if (status < 0) throw std::runtime_error("SHA-256 operation failed: " + std::to_string(status));
}

class Sha256Hash {
    struct Algorithm {
        BCRYPT_ALG_HANDLE handle = nullptr;
        Algorithm() {
            CheckHash(BCryptOpenAlgorithmProvider(&handle, BCRYPT_SHA256_ALGORITHM, nullptr, 0));
        }
        ~Algorithm() { BCryptCloseAlgorithmProvider(handle, 0); }
    };
    BCRYPT_HASH_HANDLE hash_ = nullptr;

public:
    Sha256Hash() {
        static const Algorithm provider;
        CheckHash(BCryptCreateHash(provider.handle, &hash_, nullptr, 0, nullptr, 0, 0));
    }
    ~Sha256Hash() { BCryptDestroyHash(hash_); }
    Sha256Hash(const Sha256Hash&) = delete;
    Sha256Hash& operator=(const Sha256Hash&) = delete;

    void Add(UCHAR* bytes, ULONG count) {
        CheckHash(BCryptHashData(hash_, bytes, count, 0));
    }

    std::string Finish() {
        std::array<UCHAR, 32> digest{};
        CheckHash(BCryptFinishHash(hash_, digest.data(), static_cast<ULONG>(digest.size()), 0));
        constexpr char digits[] = "0123456789abcdef";
        std::string result;
        result.reserve(64);
        for (const UCHAR value : digest) {
            result += digits[value >> 4];
            result += digits[value & 15];
        }
        return result;
    }
};

std::string HashStream(std::istream& input) {
    Sha256Hash hash;
    std::array<UCHAR, 65536> buffer{};
    while (input) {
        input.read(reinterpret_cast<char*>(buffer.data()), buffer.size());
        hash.Add(buffer.data(), static_cast<ULONG>(input.gcount()));
    }
    if (!input.eof()) throw std::runtime_error("File identity read failed");
    return hash.Finish();
}

void SeekPe(HANDLE file, std::uint64_t offset) {
    LARGE_INTEGER position{};
    position.QuadPart = static_cast<LONGLONG>(offset);
    if (!SetFilePointerEx(file, position, nullptr, FILE_BEGIN)) {
        throw std::runtime_error("Cannot seek to PE image data");
    }
}

void ReadPeBytes(HANDLE file, void* buffer, DWORD count) {
    DWORD read = 0;
    if (!ReadFile(file, buffer, count, &read, nullptr) || read != count) {
        throw std::runtime_error("PE image data is truncated");
    }
}

template <typename T>
T ReadPe(HANDLE input, std::uint64_t offset) {
    SeekPe(input, offset);
    T value{};
    ReadPeBytes(input, &value, sizeof(value));
    return value;
}

std::vector<ByteRange> PeImageRanges(HANDLE input, std::uint64_t size) {
    const auto dos = ReadPe<IMAGE_DOS_HEADER>(input, 0);
    if (dos.e_magic != IMAGE_DOS_SIGNATURE || dos.e_lfanew < static_cast<LONG>(sizeof(dos)) ||
        static_cast<std::uint64_t>(dos.e_lfanew) + 24 > size) {
        throw std::runtime_error("Invalid PE DOS header");
    }
    const auto pe = static_cast<std::uint64_t>(dos.e_lfanew);
    if (ReadPe<DWORD>(input, pe) != IMAGE_NT_SIGNATURE) {
        throw std::runtime_error("Invalid PE signature");
    }
    const auto header = ReadPe<IMAGE_FILE_HEADER>(input, pe + 4);
    const auto optional = pe + 24;
    const auto sections = optional + header.SizeOfOptionalHeader;
    if (header.SizeOfOptionalHeader < 2 || sections > size) {
        throw std::runtime_error("Invalid PE optional header");
    }
    const auto magic = ReadPe<WORD>(input, optional);
    const auto directoryOffset = magic == IMAGE_NT_OPTIONAL_HDR32_MAGIC ? 96u : 112u;
    if ((magic != IMAGE_NT_OPTIONAL_HDR32_MAGIC && magic != IMAGE_NT_OPTIONAL_HDR64_MAGIC) ||
        header.SizeOfOptionalHeader < directoryOffset) {
        throw std::runtime_error("Invalid PE optional header");
    }
    const auto directoryCount = ReadPe<DWORD>(input, optional + directoryOffset - 4);
    if (directoryCount > (header.SizeOfOptionalHeader - directoryOffset) / sizeof(IMAGE_DATA_DIRECTORY)) {
        throw std::runtime_error("PE data directories are out of bounds");
    }
    const auto headerSize = ReadPe<DWORD>(input, optional + 60);
    if (sections + header.NumberOfSections * sizeof(IMAGE_SECTION_HEADER) > headerSize ||
        headerSize > size) {
        throw std::runtime_error("PE section table is out of bounds");
    }
    std::uint64_t imageEnd = headerSize;
    for (unsigned index = 0; index < header.NumberOfSections; ++index) {
        const auto section = ReadPe<IMAGE_SECTION_HEADER>(input, sections + index * sizeof(IMAGE_SECTION_HEADER));
        if (section.SizeOfRawData != 0) {
            const auto end = static_cast<std::uint64_t>(section.PointerToRawData) + section.SizeOfRawData;
            if (section.PointerToRawData < headerSize || end > size) {
                throw std::runtime_error("PE section data is out of bounds");
            }
            imageEnd = std::max(imageEnd, end);
        }
    }

    const auto checksum = optional + 64;
    std::vector<ByteRange> ranges{{0, checksum}};
    auto cursor = checksum + 4;
    if (directoryCount > IMAGE_DIRECTORY_ENTRY_SECURITY) {
        const auto security = optional + directoryOffset +
            IMAGE_DIRECTORY_ENTRY_SECURITY * sizeof(IMAGE_DATA_DIRECTORY);
        const auto certificate = ReadPe<IMAGE_DATA_DIRECTORY>(input, security);
        ranges.emplace_back(cursor, security);
        cursor = security + sizeof(IMAGE_DATA_DIRECTORY);
        if (certificate.VirtualAddress != 0 || certificate.Size != 0) {
            // A certificate must be outside every byte mapped as image data.
            const auto end = static_cast<std::uint64_t>(certificate.VirtualAddress) + certificate.Size;
            if (certificate.VirtualAddress < imageEnd || certificate.VirtualAddress % 8 != 0 ||
                certificate.Size < 8 || end > size) {
                throw std::runtime_error("PE certificate table is out of bounds");
            }
            ranges.emplace_back(cursor, certificate.VirtualAddress);
            cursor = end;
        }
    }
    ranges.emplace_back(cursor, size);
    return ranges;
}


class JsonInput final {
public:
    JsonInput(il2cpp::Runtime& runtime, std::string_view text) : runtime_(runtime) {
        try {
            auto* type = runtime_.FindClass("Newtonsoft.Json.Linq", "JObject", "Newtonsoft.Json");
            std::array<void*, 1> args{Hold(runtime_.NewString(text))};
            root = Hold(runtime_.CallStatic(type, "Parse", args));
            RequireKind(root, "Object", "root");
        } catch (...) {
            Release();
            throw;
        }
    }

    ~JsonInput() { Release(); }

    Object* Get(Object* object, std::string_view name) {
        RequireKind(object, "Object", name);
        std::array<void*, 1> args{Hold(runtime_.NewString(name))};
        auto* result = runtime_.Call(object, "GetValue", args);
        if (result == nullptr) throw std::runtime_error("Battle input field missing: " + std::string(name));
        return result;
    }

    bool Has(Object* object, std::string_view name) {
        RequireKind(object, "Object", name);
        std::array<void*, 1> args{Hold(runtime_.NewString(name))};
        return runtime_.Call(object, "GetValue", args) != nullptr;
    }

    bool IsNull(Object* token) { return Kind(token) == KindValue("Null"); }

    std::string TextValue(Object* token, std::string_view name, bool allow_empty = false) {
        RequireKind(token, "String", name);
        auto* value = runtime_.Call(token, "get_Value");
        auto text = runtime_.ReadString(value);
        if ((!allow_empty && text.empty()) || text.size() > 4096 || text.find('\0') != std::string::npos) {
            throw std::runtime_error("Battle input string invalid: " + std::string(name));
        }
        return text;
    }

    std::string Text(Object* object, std::string_view name) {
        return TextValue(Get(object, name), name);
    }

    bool Boolean(Object* object, std::string_view name) {
        auto* token = Get(object, name);
        RequireKind(token, "Boolean", name);
        return *static_cast<const bool*>(runtime_.Unbox(runtime_.Call(token, "get_Value")));
    }

    std::string OptionalText(Object* object, std::string_view name) {
        return IsNull(Get(object, name)) ? std::string{} : Text(object, name);
    }

    std::optional<std::string> NullableText(Object* object, std::string_view name) {
        auto* token = Get(object, name);
        if (IsNull(token)) return std::nullopt;
        return TextValue(token, name, true);
    }

    void CheckObjectSize(Object* object, std::size_t expected, std::string_view name) {
        RequireKind(object, "Object", name);
        auto* boxed = runtime_.Call(object, "get_Count");
        const auto count = *static_cast<const std::int32_t*>(runtime_.Unbox(boxed));
        if (count < 0 || static_cast<std::size_t>(count) != expected) {
            throw std::runtime_error("Battle input contains unexpected fields: " + std::string(name));
        }
    }

    std::int32_t Integer(Object* object, std::string_view name, std::int32_t minimum = 0) {
        return IntegerValue(Get(object, name), name, minimum);
    }

    std::int32_t IntegerValue(Object* token, std::string_view name, std::int32_t minimum) {
        const auto kind = Kind(token);
        if (kind == KindValue("Float")) {
            const auto number = ReadNumber(token);
            if (std::isfinite(number) && std::trunc(number) == number && number >= minimum &&
                    number <= std::numeric_limits<std::int32_t>::max()) {
                return static_cast<std::int32_t>(number);
            }
            throw std::runtime_error("Battle input integer invalid: " + std::string(name));
        }
        if (kind != KindValue("Integer")) {
            throw std::runtime_error("Battle input JSON type mismatch: " + std::string(name));
        }
        auto text = runtime_.ReadString(Hold(runtime_.Call(token, "ToString")));
        std::int32_t value = 0;
        auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
        if (parsed.ec != std::errc{} || parsed.ptr != text.data() + text.size() || value < minimum) {
            throw std::runtime_error("Battle input integer invalid: " + std::string(name));
        }
        return value;
    }

    std::uint32_t AxisInteger(Object* object, std::string_view name) {
        auto* token = Get(object, name);
        RequireKind(token, "Integer", name);
        auto text = runtime_.ReadString(Hold(runtime_.Call(token, "ToString")));
        std::uint32_t value = 0;
        const auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
        if (parsed.ec != std::errc{} || parsed.ptr != text.data() + text.size()) {
            throw std::runtime_error("Axis unsigned integer invalid: " + std::string(name));
        }
        return value;
    }

    std::string ObjectJson(Object* token, std::string_view name) {
        RequireKind(token, "Object", name);
        return runtime_.ReadString(Hold(runtime_.Call(token, "ToString")));
    }

    std::int64_t PositiveInteger64(Object* object, std::string_view name) {
        auto* token = Get(object, name);
        RequireKind(token, "Integer", name);
        auto text = runtime_.ReadString(Hold(runtime_.Call(token, "ToString")));
        std::int64_t value = 0;
        const auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
        if (parsed.ec != std::errc{} || parsed.ptr != text.data() + text.size() || value <= 0) {
            throw std::runtime_error("Session identity integer invalid: " + std::string(name));
        }
        return value;
    }

    float Number(Object* object, std::string_view name) {
        auto* token = Get(object, name);
        const auto kind = Kind(token);
        if (kind != KindValue("Integer") && kind != KindValue("Float")) {
            throw std::runtime_error("Battle input number type invalid: " + std::string(name));
        }
        const auto value = ReadNumber(token);
        if (!std::isfinite(value) || value < -std::numeric_limits<float>::max() ||
                value > std::numeric_limits<float>::max()) {
            throw std::runtime_error("Battle input number is not finite float32: " + std::string(name));
        }
        return static_cast<float>(value);
    }

    std::vector<Object*> Array(Object* object, std::string_view name, std::int32_t maximum = 2048) {
        return ArrayItems(Get(object, name), name, maximum);
    }

    std::vector<Object*> ArrayItems(Object* array, std::string_view name, std::int32_t maximum = 2048) {
        RequireKind(array, "Array", name);
        auto* boxed = runtime_.Call(array, "get_Count");
        auto count = *static_cast<const std::int32_t*>(runtime_.Unbox(boxed));
        if (count < 0 || count > maximum) throw std::runtime_error("Battle input array too large: " + std::string(name));
        std::vector<Object*> result;
        const auto* method = runtime_.FindBoundMethod(native::MethodId::JsonArrayGet);
        for (std::int32_t i = 0; i < count; ++i) {
            std::array<void*, 1> args{&i};
            result.push_back(runtime_.Call(array, method, args));
        }
        return result;
    }

    Object* root = nullptr;

private:
    double ReadNumber(Object* token) {
        std::array<void*, 1> args{token};
        auto* boxed = Hold(runtime_.Call(nullptr, runtime_.FindBoundMethod(native::MethodId::JsonNumber), args));
        return *static_cast<const double*>(runtime_.Unbox(boxed));
    }

    void Release() {
        for (auto i = roots_.rbegin(); i != roots_.rend(); ++i) runtime_.Unroot(*i);
        roots_.clear();
    }
    Object* Hold(Object* object) {
        if (object != nullptr) roots_.push_back(runtime_.Root(object));
        return object;
    }

    std::int32_t KindValue(std::string_view name) {
        auto* type = runtime_.FindClass("Newtonsoft.Json.Linq", "JTokenType", "Newtonsoft.Json");
        return runtime_.GetStaticField<std::int32_t>(type, name);
    }

    std::int32_t Kind(Object* token) {
        if (token == nullptr) throw std::runtime_error("Battle input JSON token is null");
        return *static_cast<const std::int32_t*>(runtime_.Unbox(runtime_.Call(token, "get_Type")));
    }

    void RequireKind(Object* token, std::string_view kind, std::string_view name) {
        if (Kind(token) != KindValue(kind)) throw std::runtime_error("Battle input JSON type mismatch: " + std::string(name));
    }

    il2cpp::Runtime& runtime_;
    std::vector<il2cpp::RootHandle> roots_;
};

RelicInput ReadRelic(JsonInput& json, Object* row, std::int32_t minimum_layer = 0) {
    return {json.Text(row, "id"), json.Integer(row, "layer", minimum_layer)};
}

OperatorInput ReadOperator(JsonInput& json, Object* row) {
    OperatorInput op;
    op.id = json.Text(row, "id");
    op.base_id = json.Text(row, "base_id");
    op.template_id = json.OptionalText(row, "template_id");
    op.skin_id = json.Text(row, "skin_id");
    op.skill_id = json.OptionalText(row, "skill_id");
    op.phase = json.Integer(row, "phase");
    op.level = json.Integer(row, "level", 1);
    op.potential_rank = json.Integer(row, "potential_rank");
    op.favor_battle_phase = json.Integer(row, "favor_battle_phase");
    op.skill_index = json.Integer(row, "skill_index", -1);
    op.skill_level = json.Integer(row, "skill_level", 1);
    auto* module = json.Get(row, "module");
    if (!json.IsNull(module)) op.module = ModuleInput{json.Text(module, "id"), json.Integer(module, "level", 1)};
    if (json.Has(row, "battle_masters")) {
        std::set<std::string> seen;
        for (auto* master : json.Array(row, "battle_masters")) {
            BattleMasterInput value{json.Text(master, "id"), json.Integer(master, "level", 1)};
            if (op.id != "char_4230_mcnist" || value.level > 3 ||
                (value.id != "master_mcnist_2" && value.id != "master_mcnist_3") || !seen.insert(value.id).second) {
                throw std::runtime_error("Unsupported or repeated battle mastery");
            }
            op.battle_masters.push_back(std::move(value));
        }
    }
    if (op.phase > 2 || op.potential_rank > 5 || op.skill_level > 10 || op.level > 90) {
        throw std::runtime_error("Battle input operator exceeds the supported original bounds");
    }
    return op;
}

BlackboardValueInput ReadBlackboardPair(JsonInput& json, Object* pair) {
    return {json.Text(pair, "key"), json.Number(pair, "value"),
        json.Has(pair, "valueStr") ? json.NullableText(pair, "valueStr") : std::nullopt};
}

std::vector<GeneratedEffectInput> ReadGeneratedEffects(JsonInput& json, Object* object,
                                                     std::string_view field, bool original_entry = false) {
    std::vector<GeneratedEffectInput> result;
    for (auto* row : json.Array(object, field)) {
        GeneratedEffectInput effect{json.Text(row, "key"), {}, std::nullopt};
        if (json.Has(row, "enemy_db_id")) {
            if (field != "runes") throw std::runtime_error("Enemy DB target is only valid for generated runes");
            effect.enemy_db_id = json.Text(row, "enemy_db_id");
        }
        std::set<std::string> keys;
        for (auto* pair : json.Array(row, "blackboard")) {
            auto value = ReadBlackboardPair(json, pair);
            if (!keys.insert(value.key).second && !original_entry) {
                throw std::runtime_error("Generated effect repeats a blackboard key: " + value.key);
            }
            effect.blackboard.push_back(std::move(value));
        }
        result.push_back(std::move(effect));
    }
    return result;
}

RuneSelectorInput ReadRuneSelector(JsonInput& json, Object* selector) {
    RuneSelectorInput input;
    for (const auto* name : {"professionMask", "buildableMask", "sideType", "heightTypeMask"}) {
        if (!json.Has(selector, name)) continue;
        input.integer_fields.emplace_back(name,
            json.Integer(selector, name, std::numeric_limits<std::int32_t>::min()));
    }
    for (const auto* name : {"playerSideMask", "mapLayerMask"}) {
        if (!json.Has(selector, name)) continue;
        const auto value = json.Integer(selector, name);
        if (value > std::numeric_limits<std::uint8_t>::max()) {
            throw std::runtime_error("Rune selector exceeds original byte field: " + std::string(name));
        }
        input.byte_fields.emplace_back(name, static_cast<std::uint8_t>(value));
    }
    for (const auto* name : {"charIdFilter", "charIdExcludeFilter", "enemyIdFilter", "enemyIdExcludeFilter",
            "enemyLevelTypeFilter", "enemyActionHiddenGroupFilter", "skillIdFilter", "tileKeyFilter",
            "groupTagFilter", "filterTagFilter", "filterTagExcludeFilter", "subProfessionExcludeFilter",
            "mapTagFilter"}) {
        if (!json.Has(selector, name)) continue;
        std::optional<std::vector<std::string>> filter;
        if (!json.IsNull(json.Get(selector, name))) {
            filter.emplace();
            for (auto* token : json.Array(selector, name)) {
                filter->push_back(json.TextValue(token, name, true));
            }
        }
        input.filters.emplace_back(name, std::move(filter));
    }
    json.CheckObjectSize(selector, input.integer_fields.size() + input.byte_fields.size() +
        input.filters.size(), "rune_packages[].runes[].selector");
    return input;
}

std::vector<PackedRuneInput> ReadRunePackages(JsonInput& json) {
    std::vector<PackedRuneInput> result;
    for (auto* package : json.Array(json.root, "rune_packages")) {
        json.CheckObjectSize(package, 5, "rune_packages[]");
        PackedRuneInput input{json.NullableText(package, "id"), json.Number(package, "points"),
            json.NullableText(package, "mutexGroupKey"), json.NullableText(package, "description"), {}};
        for (auto* row : json.Array(package, "runes")) {
            RuneInput rune{json.Text(row, "key"), {}, std::nullopt};
            if (json.Has(row, "selector")) rune.selector = ReadRuneSelector(json, json.Get(row, "selector"));
            json.CheckObjectSize(row, rune.selector ? 3 : 2, "rune_packages[].runes[]");
            for (auto* pair : json.Array(row, "blackboard")) {
                json.CheckObjectSize(pair, 3, "rune_packages[].runes[].blackboard[]");
                rune.blackboard.push_back(ReadBlackboardPair(json, pair));
            }
            input.runes.push_back(std::move(rune));
        }
        result.push_back(std::move(input));
    }
    return result;
}

bool ValidSha256(std::string_view hash) {
    return hash.size() == 64 && std::all_of(hash.begin(), hash.end(), [](char c) {
        return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
    });
}

std::string ReadJson(const std::filesystem::path& path, std::uintmax_t limit = PlayerInputFileLimit) {
    std::ifstream stream(path, std::ios::binary | std::ios::ate);
    if (!stream) throw std::runtime_error("Cannot read Player JSON input");
    const auto size = stream.tellg();
    if (size < 0) throw std::runtime_error("Cannot determine Player JSON input size");
    if (static_cast<std::uintmax_t>(size) > limit) {
        throw std::runtime_error("Player JSON input exceeds its size limit");
    }
    std::string content(static_cast<std::size_t>(size), '\0');
    stream.seekg(0);
    if (!stream.read(content.data(), static_cast<std::streamsize>(size)) ||
            stream.peek() != std::char_traits<char>::eof() || stream.bad()) {
        throw std::runtime_error("Player JSON input changed while reading");
    }
    return content;
}

void CheckVersion(JsonInput& json, std::string_view expected) {
    if (json.Text(json.root, "material_version") != expected) {
        throw std::runtime_error("Prepared material version differs from the running Player");
    }
}

std::string ResourcePath(JsonInput& json, Object* token) {
    auto path = json.TextValue(token, "selected_paths");
    if (path.starts_with('/') || path.find('\\') != path.npos || path.find(':') != path.npos ||
        path.find("..") != path.npos) throw std::runtime_error("Invalid prepared resource relative path");
    return path;
}
}  // namespace

std::string FileSha256(const std::filesystem::path& path) {
    struct File {
        HANDLE handle;
        ~File() { if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle); }
    } input{CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
        nullptr, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, nullptr)};
    if (input.handle == INVALID_HANDLE_VALUE) {
        throw std::runtime_error("Cannot read file identity: " + path.string());
    }
    Sha256Hash hash;
    std::array<UCHAR, 256 * 1024> buffer;
    while (true) {
        DWORD read = 0;
        if (!ReadFile(input.handle, buffer.data(), static_cast<DWORD>(buffer.size()), &read, nullptr)) {
            throw std::runtime_error("File identity read failed: " + path.string());
        }
        if (read == 0) return hash.Finish();
        hash.Add(buffer.data(), read);
    }
}

namespace {

struct PeFile {
    HANDLE handle;
    ~PeFile() { if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle); }
};

std::string HashPeImage(HANDLE file) {
    LARGE_INTEGER size{};
    if (!GetFileSizeEx(file, &size) || size.QuadPart < 0) {
        throw std::runtime_error("Cannot determine PE file size");
    }
    const auto ranges = PeImageRanges(file, static_cast<std::uint64_t>(size.QuadPart));
    Sha256Hash hash;
    std::array<UCHAR, 65536> buffer{};
    for (const auto& [start, end] : ranges) {
        SeekPe(file, start);
        for (auto remaining = end - start; remaining != 0;) {
            const auto count = static_cast<DWORD>(std::min<std::uint64_t>(remaining, buffer.size()));
            ReadPeBytes(file, buffer.data(), count);
            hash.Add(buffer.data(), count);
            remaining -= count;
        }
    }
    return hash.Finish();
}

}  // namespace

std::string PeImageSha256(const std::filesystem::path& path) {
    PeFile file{CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ,
        nullptr, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, nullptr)};
    if (file.handle == INVALID_HANDLE_VALUE) {
        throw std::runtime_error("Cannot read PE image identity: " + path.string());
    }
    return HashPeImage(file.handle);
}

std::string CachedPeImageSha256(const std::filesystem::path& path) {
    const auto canonical = std::filesystem::canonical(path);
    // Hold a read handle that excludes writers and replacements during hashing.
    PeFile input{CreateFileW(canonical.c_str(), GENERIC_READ, FILE_SHARE_READ,
        nullptr, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, nullptr)};
    if (input.handle == INVALID_HANDLE_VALUE) {
        throw std::runtime_error("Cannot read PE file identity: " + path.string());
    }
    const auto identity = [&] {
        BY_HANDLE_FILE_INFORMATION info{};
        if (!GetFileInformationByHandle(input.handle, &info)) {
            throw std::runtime_error("Cannot inspect PE file identity: " + path.string());
        }
        return std::tuple{info.dwVolumeSerialNumber, info.nFileIndexHigh,
            info.nFileIndexLow, info.nFileSizeHigh, info.nFileSizeLow,
            info.ftLastWriteTime.dwHighDateTime, info.ftLastWriteTime.dwLowDateTime,
            info.ftCreationTime.dwHighDateTime, info.ftCreationTime.dwLowDateTime};
    };
    using Identity = decltype(identity());
    static std::mutex mutex;
    static std::map<std::filesystem::path, std::pair<Identity, std::string>> verified;
    const std::lock_guard guard(mutex);
    const auto before = identity();
    const auto found = verified.find(canonical);
    if (found != verified.end() && found->second.first == before) {
        return found->second.second;
    }
    auto digest = HashPeImage(input.handle);
    if (identity() != before) {
        throw std::runtime_error("PE file changed while hashing: " + path.string());
    }
    verified.insert_or_assign(canonical, std::pair{before, digest});
    return digest;
}

void VerifyRuntimeFiles(const std::filesystem::path& runtime_directory) {
    // The Player owns this deployed directory for the lifetime of its lease.
    static std::filesystem::path verified;
    const auto canonical = std::filesystem::canonical(runtime_directory);
    if (canonical == verified) return;
    const auto verify = [&](const char* relative_path, const std::string& actual, std::string_view expected) {
        if (actual != expected) {
            throw std::runtime_error(std::string("Unsupported deployed runtime file ") +
                relative_path + " for " + std::string(RuntimeProfileId) +
                ": SHA-256 " + actual + " differs from " + std::string(expected));
        }
    };
    constexpr auto binary = "GameAssembly.dll";
    constexpr auto metadata = "ArkRoguePlayer_Data/il2cpp_data/Metadata/global-metadata.dat";
    verify(binary, CachedPeImageSha256(runtime_directory / binary), RuntimeBinaryPeSha256);
    verify(metadata, FileSha256(runtime_directory / metadata), RuntimeMetadataSha256);
    verified = canonical;
}

std::string TextSha256(std::string_view text) {
    std::istringstream input{std::string(text)};
    return HashStream(input);
}

std::string QuoteJson(std::string_view text) {
    constexpr char hex[] = "0123456789abcdef";
    std::string result = "\"";
    for (unsigned char c : text) {
        if (c == '"' || c == '\\') { result += '\\'; result += static_cast<char>(c); }
        else if (c < 0x20) { result += "\\u00"; result += hex[c >> 4]; result += hex[c & 15]; }
        else result += static_cast<char>(c);
    }
    return result + '"';
}

std::filesystem::path PathFromUtf8(std::string_view text) {
    std::u8string bytes(text.size(), u8'\0');
    std::memcpy(bytes.data(), text.data(), text.size());
    return std::filesystem::path(bytes);
}

std::filesystem::path ConfigurationPathFromCommandLine(const std::filesystem::path& launch_directory) {
    int count = 0;
    auto** args = CommandLineToArgvW(GetCommandLineW(), &count);
    if (args == nullptr) throw std::runtime_error("Cannot parse Player command line");
    std::filesystem::path result;
    bool environment_only = false;
    try {
        for (int i = 1; i < count; ++i) {
            if (std::wstring_view(args[i]) == L"--environment-only") { environment_only = true; continue; }
            if (std::wstring_view(args[i]) != L"--battle-config") continue;
            if (!result.empty() || i + 1 == count) throw std::runtime_error("Expected one --battle-config <snapshot.json>");
            result = args[++i];
            if (result.is_relative()) result = launch_directory / result;
        }
        if (environment_only && !result.empty()) throw std::runtime_error("Environment-only launch cannot include a battle config");
        if (!environment_only && (result.empty() || !std::filesystem::is_regular_file(result))) {
            throw std::runtime_error("A validated --battle-config <snapshot.json> is required");
        }
    } catch (...) { LocalFree(args); throw; }
    LocalFree(args);
    return result;
}

std::filesystem::path RecordsPathFromCommandLine(const std::filesystem::path& launch_directory) {
    int count = 0;
    auto** args = CommandLineToArgvW(GetCommandLineW(), &count);
    if (args == nullptr) throw std::runtime_error("Cannot parse records directory");
    // 默认遵循 <状态根>/runtime/player 与 <状态根>/records 布局。
    auto result = std::filesystem::current_path().parent_path().parent_path() / L"records";
    bool found = false;
    try {
        for (int index = 1; index < count; ++index) {
            if (std::wstring_view(args[index]) != L"--records") continue;
            if (found || index + 1 == count) throw std::runtime_error("Expected one --records <directory>");
            result = args[++index];
            if (result.empty()) throw std::runtime_error("Records directory is empty");
            if (result.is_relative()) result = launch_directory / result;
            found = true;
        }
    } catch (...) { LocalFree(args); throw; }
    LocalFree(args);
    return result;
}

DevChannelOptions DevChannelOptionsFromCommandLine() {
    int count = 0;
    auto** args = CommandLineToArgvW(GetCommandLineW(), &count);
    if (args == nullptr) throw std::runtime_error("Cannot parse Player command line");
    DevChannelOptions options;
    try {
        for (int index = 1; index < count; ++index) {
            const std::wstring_view arg(args[index]);
            if (arg == L"--enable-battle-commands") {
                if (options.enable_commands) {
                    throw std::runtime_error("Expected at most one --enable-battle-commands");
                }
                options.enable_commands = true;
            } else if (arg == L"--enable-diagnostics") {
                if (options.enable_diagnostics) {
                    throw std::runtime_error("Expected at most one --enable-diagnostics");
                }
                options.enable_diagnostics = true;
            }
        }
    } catch (...) {
        LocalFree(args);
        throw;
    }
    LocalFree(args);
    return options;
}

BattleConfiguration ReadBattleConfiguration(il2cpp::Runtime& runtime, const std::filesystem::path& path) {
    auto raw = ReadJson(path);
    JsonInput json(runtime, raw);
    if (json.Text(json.root, "schema") != BattleInputSchema) {
        throw std::runtime_error("Unsupported battle input schema");
    }
    BattleConfiguration result;
    result.material_version = json.Text(json.root, "material_version");
    result.source_json = raw;
    std::istringstream source(raw);
    result.snapshot_sha256 = HashStream(source);
    result.source_manifest_sha256 = json.Text(json.root, "source_manifest_sha256");
    result.config_sha256 = json.Text(json.root, "config_sha256");
    result.catalog_sha256 = json.Text(json.root, "catalog_sha256");
    for (const auto* hash : {&result.config_sha256, &result.catalog_sha256, &result.source_manifest_sha256}) {
        if (!ValidSha256(*hash)) {
            throw std::runtime_error("Battle input identity is not SHA-256");
        }
    }
    auto* stage = json.Get(json.root, "stage");
    result.stage_id = json.Text(stage, "id");
    result.stage_name = json.Text(stage, "name");
    result.stage_code = json.Text(stage, "code");
    result.level_id = json.Text(stage, "level_id");
    result.difficulty = json.Integer(stage, "difficulty");
    if (json.Has(stage, "standard")) {
        auto* standard = json.Get(stage, "standard");
        result.standard_group = json.Integer(standard, "diff_group");
        result.standard_type = json.Text(standard, "stage_type");
        if (!ValidSha256(json.Text(standard, "table_sha256")) ||
            (result.standard_type != "MAIN" && result.standard_type != "SUB" &&
             result.standard_type != "DAILY" && result.standard_type != "ACTIVITY") ||
            (result.difficulty != 1 && result.difficulty != 2)) {
            throw std::runtime_error("Unsupported standard stage input");
        }
    }
    for (auto* row : json.Array(json.root, "operators")) {
        result.operators.push_back(ReadOperator(json, row));
    }
    if (result.operators.empty()) {
        throw std::runtime_error("Battle input has no operators");
    }
    if (json.Has(json.root, "rune_packages")) {
        result.rune_packages = ReadRunePackages(json);
    }
    result.node_type = json.Integer(stage, "node_type");
    auto* rogue = json.Get(json.root, "roguelike");
    result.topic_id = json.Text(rogue, "topic_id");
    result.seed = json.Integer(rogue, "seed");
    if (result.seed == std::numeric_limits<std::int32_t>::max()) throw std::runtime_error("Roguelike seed cannot overflow its original secondary stream");
    result.hp = json.Integer(rogue, "hp", 1);
    result.max_hp = json.Integer(rogue, "max_hp", 1);
    result.shield = json.Integer(rogue, "shield");
    result.gold = json.Integer(rogue, "gold");
    result.remain_population = json.Integer(rogue, "remain_population");
    if (result.hp > result.max_hp) throw std::runtime_error("Battle input HP exceeds max HP");
    for (auto* row : json.Array(rogue, "relics")) result.relics.push_back(ReadRelic(json, row));
    auto* squad = json.Get(rogue, "squad");
    if (!json.IsNull(squad)) {
        result.squad = ReadRelic(json, squad);
        if (json.Has(squad, "relic_id") && json.Text(squad, "relic_id") != result.squad->id) {
            throw std::runtime_error("roguelike.squad.relic_id does not match the original squad id");
        }
    }
    const auto indexed_targets = [&](Object* object, std::string_view field,
                                     std::string_view indices_field) {
        std::vector<std::string> values;
        std::vector<std::size_t> indices;
        for (auto* token : json.Array(object, field)) {
            values.push_back(json.TextValue(token, field));
        }
        if (json.Has(object, indices_field)) {
            auto raw_indices = json.Array(object, indices_field);
            if (raw_indices.size() != values.size()) {
                throw std::runtime_error("Entry state operator_indices count does not match operators");
            }
            std::set<std::size_t> seen;
            for (std::size_t i = 0; i < values.size(); ++i) {
                const auto index = static_cast<std::size_t>(
                    json.IntegerValue(raw_indices[i], indices_field, 0));
                if (index >= result.operators.size() ||
                    result.operators[index].base_id != values[i] ||
                    !seen.insert(index).second) {
                    throw std::runtime_error(
                        "Entry state target slot index is invalid or repeated: " + values[i]);
                }
                indices.push_back(index);
            }
            return std::pair{std::move(values), std::move(indices)};
        }
        std::set<std::string> seen;
        for (const auto& id : values) {
            std::optional<std::size_t> matched;
            for (std::size_t i = 0; i < result.operators.size(); ++i) {
                if (result.operators[i].base_id == id) {
                    if (matched.has_value()) {
                        throw std::runtime_error(
                            "Ambiguous entry state target matches multiple configured operators: " + id);
                    }
                    matched = i;
                }
            }
            if (!matched.has_value() || !seen.insert(id).second) {
                throw std::runtime_error("Entry state target is not a distinct configured operator: " + id);
            }
            indices.push_back(*matched);
        }
        return std::pair{std::move(values), std::move(indices)};
    };
    const auto emergency_targets = [&](Object* object, std::string_view field) {
        std::map<std::string, std::size_t> configured_counts;
        for (const auto& op : result.operators) {
            ++configured_counts[op.base_id];
        }
        std::vector<std::string> values;
        std::map<std::string, std::size_t> seen_counts;
        for (auto* token : json.Array(object, field)) {
            auto id = json.TextValue(token, field);
            const auto found = configured_counts.find(id);
            if (found == configured_counts.end() || ++seen_counts[id] > found->second) {
                throw std::runtime_error("Entry state target is not a distinct configured operator: " + id);
            }
            values.push_back(std::move(id));
        }
        return values;
    };
    if (json.Has(rogue, "topic_entry")) {
        auto* entry = json.Get(rogue, "topic_entry");
        if (json.Has(entry, "scrap_inventory")) {
            auto* inventory = json.Get(entry, "scrap_inventory");
            auto* value = json.Get(inventory, "value");
            result.topic_entry.scrap_inventory = ScrapInventoryInput{
                json.Integer(inventory, "count"),
                json.Integer(inventory, "limit"),
                json.IsNull(value) ? std::nullopt : std::optional{json.Integer(inventory, "value")}
            };
        }
        if (json.Has(entry, "wind_direction")) {
            auto wind = json.Text(entry, "wind_direction");
            if (wind != "UP" && wind != "RIGHT" && wind != "DOWN" && wind != "LEFT") {
                throw std::runtime_error("Invalid storm direction");
            }
            result.topic_entry.wind_direction = std::move(wind);
        }
        if (json.Has(entry, "outer_buffs")) {
            result.topic_outer_buffs = ReadGeneratedEffects(json, entry, "outer_buffs", true);
        }
        if (json.Has(entry, "enemy_hp_ratios")) {
            std::set<std::string> enemies;
            for (auto* row : json.Array(entry, "enemy_hp_ratios")) {
                auto id = json.Text(row, "id");
                const auto ratio = json.Number(row, "ratio");
                if (ratio < 0.0f || ratio > 1.0f || !enemies.insert(id).second) {
                    throw std::runtime_error("Invalid or repeated enemy HP ratio: " + id);
                }
                result.enemy_hp_ratios.emplace_back(std::move(id), ratio);
            }
        }
        if (json.Has(entry, "temporary_operators")) {
            std::set<std::int32_t> instance_ids;
            for (auto* row : json.Array(entry, "temporary_operators")) {
                const auto instance_id = json.Integer(row, "player_instance_id", 1);
                if (static_cast<std::size_t>(instance_id) <= result.operators.size() ||
                        !instance_ids.insert(instance_id).second) {
                    throw std::runtime_error("Temporary operator instance ID conflicts with the battle roster");
                }
                result.temporary_operators.push_back({ReadOperator(json, row), instance_id});
            }
        }
    }
    if (json.Has(rogue, "generated_effects")) {
        auto* effects = json.Get(rogue, "generated_effects");
        const auto mode = json.Has(effects, "source_mode")
            ? json.Text(effects, "source_mode") : "reconstructed";
        if (json.Text(effects, "schema") != "arkrogue-background-effects-v1" ||
                json.Text(effects, "rule_set").empty() ||
                (mode != "reconstructed" && mode != "original_entry")) {
            throw std::runtime_error("Unsupported generated background effect schema or source mode");
        }
        const bool original_entry = mode == "original_entry";
        result.generated_effects = GeneratedEffectsInput{
            ReadGeneratedEffects(json, effects, "outer_buffs", original_entry), ReadGeneratedEffects(json, effects, "runes"),
            original_entry};
        if (original_entry && !result.generated_effects->runes.empty()) {
            throw std::runtime_error("Original roguelike entry effects cannot include reconstructed runes");
        }
    }
    if (json.Has(rogue, "entry")) {
        auto* entry = json.Get(rogue, "entry");
        if (json.Has(entry, "initial_cost")) {
            result.entry.initial_cost = json.Integer(entry, "initial_cost", 0);
        }
        result.entry.emergency_operators = emergency_targets(entry, "emergency_operators");
        if (json.Has(entry, "box_layout")) {
            auto* layout = json.Get(entry, "box_layout");
            if (json.Text(layout, "stage_id") != result.stage_id) {
                throw std::runtime_error("Box layout belongs to another stage");
            }
            result.entry.boxes.emplace();
            if (json.Has(layout, "replace_types")) {
                for (auto* token : json.Array(layout, "replace_types")) {
                    if (!result.entry.replaced_box_types.insert(json.TextValue(token, "replace_types")).second) {
                        throw std::runtime_error("Repeated original box replacement type");
                    }
                }
            }
            for (auto* row : json.Array(layout, "boxes")) {
                EntryStateInput::Box box{json.Text(row, "type"), json.Text(row, "source_level_id"),
                    json.Text(row, "source_field"), json.Text(row, "source_alias"),
                    json.TextValue(json.Get(row, "branch_id"), "branch_id", true), json.Integer(row, "row"), json.Integer(row, "col")};
                if (box.source_field != "predefines" && box.source_field != "hardPredefines") {
                    throw std::runtime_error("Unknown original box source field");
                }
                result.entry.replaced_box_types.insert(box.type);
                result.entry.boxes->push_back(std::move(box));
            }
        }
        if (json.Has(entry, "special_enemies")) {
            auto* selection = json.Get(entry, "special_enemies");
            for (auto* event : json.Array(selection, "events")) {
                if (json.Text(selection, "stage_id") != result.stage_id) {
                    throw std::runtime_error("Special enemy selection belongs to another stage");
                }
                const auto id = json.TextValue(event, "events");
                if (!result.entry.special_enemy_events.insert(id).second) {
                    throw std::runtime_error("Repeated special enemy event");
                }
            }
        }
        std::set<std::string> seen;
        for (auto* row : json.Array(entry, "char_buffs")) {
            auto [ops, op_indices] = indexed_targets(row, "operators", "operator_indices");
            CharacterBuffInput buff{
                json.Text(row, "id"), std::move(ops), std::move(op_indices)};
            if (buff.operators.empty() || !seen.insert(buff.id).second) {
                throw std::runtime_error("Entry state character buff has no targets or repeats an ID");
            }
            result.entry.char_buffs.push_back(std::move(buff));
        }
        if (json.Has(entry, "random_targets")) {
            std::set<std::pair<std::int32_t, std::int32_t>> keys;
            for (auto* row : json.Array(entry, "random_targets")) {
                auto [ops, op_indices] = indexed_targets(row, "operators", "operator_indices");
                RandomTargetInput selection{json.Text(row, "feature_key"), std::move(ops),
                    std::move(op_indices), json.Integer(row, "relic_index"), json.Integer(row, "feature_index")};
                if ((selection.feature_key != "char_random_target_attribute" && selection.feature_key != "layer_char_random_target_attribute") ||
                    selection.operators.size() != 1 || selection.relic_index < 0 ||
                    static_cast<std::size_t>(selection.relic_index) >= result.relics.size() || selection.feature_index < 0 ||
                    !keys.insert({selection.relic_index, selection.feature_index}).second) {
                    throw std::runtime_error("Unsupported or repeated original random target selection");
                }
                result.entry.random_targets.push_back(std::move(selection));
            }
        }
    }
    if (result.standard_group &&
        (result.node_type != 0 || result.rune_packages || result.generated_effects ||
         !result.relics.empty() || result.squad || json.Has(rogue, "entry") ||
         json.Has(rogue, "topic_entry") || result.operation_record || result.axis)) {
        throw std::runtime_error("Standard stage cannot carry topic effects or an operation record");
    }
    return result;
}

namespace {
std::filesystem::path InventoryFile(const PreparedResources& resources,
        const std::filesystem::path& runtime_root, std::string_view relative,
        std::string_view storage) {
    constexpr std::string_view prefix = "Arknights_Data/";
    if (!relative.starts_with(prefix) || relative.find("..") != relative.npos ||
            relative.find_first_of("\\:") != relative.npos) {
        throw std::runtime_error("Invalid inventory resource path");
    }
    const bool shared = relative.starts_with("Arknights_Data/StreamingAssets/") ||
                        relative.starts_with("Arknights_Data/PersistentData/");
    if (storage != (shared ? "resource" : "runtime")) {
        throw std::runtime_error("Inventory resource storage differs from its path");
    }
    const auto root = std::filesystem::canonical(shared ? resources.resource_root : runtime_root);
    const auto file = std::filesystem::weakly_canonical(root / PathFromUtf8(relative.substr(prefix.size())));
    const auto child = file.lexically_relative(root);
    if (child.empty() || child.is_absolute() || *child.begin() == L"..") {
        throw std::runtime_error("Inventory file escapes its storage root");
    }
    return file;
}

void BindResourceManifest(il2cpp::Runtime& runtime, PreparedResources& resources,
                          const PreparedResources* current = nullptr) {
    const auto directory = resources.resource_root / L"PersistentData/Bundles";
    // 该清单会随库存追加而重写；只读取并固定其版本与完整索引身份。
    JsonInput json(runtime, ReadJson(directory / L"hot_update_list.json", 16 * 1024 * 1024));
    if (json.Text(json.root, "versionId") != resources.material_version) {
        throw std::runtime_error("Offline hot-update manifest belongs to another material version");
    }
    const auto name = json.Text(json.root, "manifestName");
    const auto format = json.Text(json.root, "manifestVersion");
    const auto path = PathFromUtf8(name);
    if (path.is_absolute() || path.filename() != path || path.extension() != L".idx" ||
        name.find_first_of("\\/:") != name.npos || name.find("..") != name.npos) {
        throw std::runtime_error("Offline resource manifest index name is invalid");
    }
    const std::string relative = "Arknights_Data/PersistentData/Bundles/" + name;
    if (!resources.paths.contains(relative) || !resources.file_hashes.contains(relative)) {
        throw std::runtime_error("Offline resource manifest index is outside the verified startup inventory");
    }
    if (current != nullptr && (name != current->manifest_name || format != current->manifest_format)) {
        throw std::runtime_error("Resource addition attempts to replace the running Player manifest identity");
    }
    std::size_t matches = 0;
    for (auto* entry : json.Array(json.root, "abInfos")) {
        if (json.Text(entry, "name") != name) continue;
        ++matches;
        if (json.Integer(entry, "cat") != 1 ||
            json.Integer(entry, "abSize") != static_cast<std::int64_t>(std::filesystem::file_size(directory / path))) {
            throw std::runtime_error("Offline manifest index record differs from the verified complete index");
        }
    }
    if (matches != 1) throw std::runtime_error("Offline manifest does not identify one complete resource index");
    resources.manifest_name = name;
    resources.manifest_format = format;
}
struct FileVerification {
    std::filesystem::path file;
    std::uintmax_t bytes;
    std::string sha256;
    std::string relative_path;
};

void VerifyInventory(std::span<const FileVerification> files, std::string_view message) {
    if (files.empty()) return;
    const auto workers = std::min({files.size(), std::size_t{8},
        static_cast<std::size_t>(std::max(1u, std::thread::hardware_concurrency()))});
    std::atomic_size_t next{0};
    std::atomic_bool failed{false};
    std::mutex failure_lock;
    std::exception_ptr failure;
    const auto verify = [&] {
        try {
            while (!failed.load()) {
                const auto index = next.fetch_add(1);
                if (index >= files.size()) return;
                const auto& row = files[index];
                if (std::filesystem::file_size(row.file) != row.bytes ||
                    FileSha256(row.file) != row.sha256) {
                    throw std::runtime_error(std::string(message) + row.relative_path);
                }
            }
        } catch (...) {
            failed.store(true);
            std::lock_guard lock(failure_lock);
            if (!failure) failure = std::current_exception();
        }
    };
    {
        std::vector<std::jthread> threads;
        threads.reserve(workers - 1);
        for (std::size_t worker = 1; worker < workers; ++worker) {
            threads.emplace_back(verify);
        }
        verify();
    }
    if (failure) std::rethrow_exception(failure);
}
}  // namespace

PreparedResources ReadPreparedResources(il2cpp::Runtime& runtime, const std::filesystem::path& path,
                                       const std::filesystem::path& data_directory, void* log) {
    const auto started = GetTickCount64();
    JsonInput json(runtime, ReadJson(path));
    if (json.Text(json.root, "schema") != PreparedResourcesSchema) {
        throw std::runtime_error("Prepared resource inventory schema is unsupported");
    }
    auto* profile = json.Get(json.root, "runtime_profile");
    constexpr std::array fields{
        std::pair{"profile_id", RuntimeProfileId},
        std::pair{"binary_pe_sha256", RuntimeBinaryPeSha256},
        std::pair{"metadata_sha256", RuntimeMetadataSha256},
    };
    for (const auto& [field, expected] : fields) {
        if (json.Text(profile, field) != expected) {
            throw std::runtime_error(std::string("Unsupported prepared runtime_profile.") +
                field + " (expected " + std::string(expected) + ")");
        }
    }
    const auto runtime_started = GetTickCount64();
    VerifyRuntimeFiles(data_directory.parent_path());
    const auto runtime_ms = GetTickCount64() - runtime_started;
    PreparedResources result;
    result.material_version = json.Text(json.root, "material_version");
    if (json.Has(json.root, "scene_pairs_output")) {
        const auto text = json.Text(json.root, "scene_pairs_output");
        if (text.empty() || text.find('\0') != text.npos || text.find_first_of("\r\n") != text.npos) {
            throw std::runtime_error("scene_pairs_output must be an absolute path without control characters");
        }
        auto output = PathFromUtf8(text);
        if (!output.is_absolute()) {
            throw std::runtime_error("scene_pairs_output must be an absolute path without control characters");
        }
        result.scene_pairs_output = std::move(output);
    }
    result.state_root = std::filesystem::canonical(PathFromUtf8(json.Text(json.root, "state_root")));
    const auto expected_state = std::filesystem::canonical(data_directory.parent_path().parent_path().parent_path());
    if (result.state_root != expected_state) throw std::runtime_error("Resource state root differs from runtime");
    result.resource_root = std::filesystem::canonical(PathFromUtf8(json.Text(json.root, "resource_root")));
    const auto relative_root = result.resource_root.lexically_relative(result.state_root / "cache" / "player-resources");
    if (relative_root.empty() || relative_root.is_absolute() || *relative_root.begin() == L"..") {
        throw std::runtime_error("Shared resource root is outside the managed store");
    }
    result.store_id = json.Text(json.root, "store_id");
    if (result.store_id.size() != 64) throw std::runtime_error("Invalid shared store identity");
    result.source_manifest_sha256 = json.Text(json.root, "source_manifest_sha256");
    result.catalog_sha256 = json.Text(json.root, "catalog_sha256");
    for (auto* token : json.Array(json.root, "selected_paths")) result.paths.insert(ResourcePath(json, token));
    for (auto* token : json.Array(json.root, "initial_snapshots")) {
        result.initial_snapshots.insert(json.TextValue(token, "initial_snapshots"));
    }
    if (result.paths.empty()) {
        throw std::runtime_error("Prepared resource inventory is empty");
    }
    auto files = json.Array(json.root, "files");
    if (files.empty()) throw std::runtime_error("Prepared resources have no converted file identities");
    constexpr std::string_view prefix = "Arknights_Data/";
    std::vector<FileVerification> checks;
    checks.reserve(files.size());
    for (auto* row : files) {
        const auto relative = json.Text(row, "path");
        if (!relative.starts_with(prefix) || !result.paths.contains(relative)) {
            throw std::runtime_error("Prepared file is outside the selected resource inventory: " + relative);
        }
        const auto file = InventoryFile(result, data_directory, relative, json.Text(row, "storage"));
        const auto hash = json.Text(row, "sha256");
        checks.push_back({file, static_cast<std::uintmax_t>(json.Integer(row, "bytes")), hash, relative});
        if (!result.file_hashes.emplace(relative, hash).second) {
            throw std::runtime_error("Duplicate prepared runtime file: " + relative);
        }
    }
    const auto files_started = GetTickCount64();
    VerifyInventory(checks, "Prepared runtime file identity mismatch: ");
    const auto files_ms = GetTickCount64() - files_started;
    BindResourceManifest(runtime, result);
    StartupTiming(log, "prepared_resources_verified", started,
        " runtime_ms=" + std::to_string(runtime_ms) + " files_ms=" + std::to_string(files_ms) +
        " files=" + std::to_string(checks.size()));
    return result;
}

PreparedResources ExtendPreparedResources(il2cpp::Runtime& runtime,
        const std::filesystem::path& record, const std::filesystem::path& data_directory,
        const PreparedResources& current) {
    JsonInput json(runtime, ReadJson(record));
    if (json.Text(json.root, "schema") != "arkrogue-resource-delta-v1") {
        throw std::runtime_error("Unsupported resource delta schema");
    }
    CheckVersion(json, current.material_version);
    if (json.Text(json.root, "store_id") != current.store_id) {
        throw std::runtime_error("Resource delta belongs to another shared store");
    }
    if (json.Text(json.root, "source_manifest_sha256") != current.source_manifest_sha256 ||
        json.Text(json.root, "catalog_sha256") != current.catalog_sha256) {
        throw std::runtime_error("Resource delta differs from the fixed version or catalog");
    }
    auto next = current;
    constexpr std::string_view prefix = "Arknights_Data/";
    std::vector<FileVerification> checks;
    for (auto* row : json.Array(json.root, "files")) {
        auto relative = json.Text(row, "path");
        if (!relative.starts_with(prefix) || relative.find("..") != relative.npos ||
                relative.find_first_of("\\:") != relative.npos) {
            throw std::runtime_error("Invalid delta file path");
        }
        auto hash = json.Text(row, "sha256");
        const auto found = current.file_hashes.find(relative);
        if (found != current.file_hashes.end() && found->second != hash) {
            throw std::runtime_error("Resource delta attempts to replace an existing file: " + relative);
        }
        if (json.Text(row, "storage") != "resource") {
            throw std::runtime_error("Runtime files cannot be added to a running Player");
        }
        const auto file = InventoryFile(current, data_directory, relative, "resource");
        checks.push_back({file, static_cast<std::uintmax_t>(json.Integer(row, "bytes")), hash, relative});
        next.paths.insert(relative);
        next.file_hashes[relative] = std::move(hash);
    }
    VerifyInventory(checks, "Resource delta file identity mismatch: ");
    BindResourceManifest(runtime, next, &current);
    return next;
}

static BattleConfiguration ReadPreparedBattleData(il2cpp::Runtime& runtime,
        const std::filesystem::path& record, const PreparedResources& resources, JsonInput& json) {
    if (json.Text(json.root, "store_id") != resources.store_id) {
        throw std::runtime_error("Prepared battle belongs to another shared store");
    }
    if (json.Text(json.root, "schema") != "arkrogue-prepared-battle-v1" ||
        json.Text(json.root, "status") != "ready" || !json.Boolean(json.root, "ready")) {
        throw std::runtime_error("Next battle has no completed preparation record");
    }
    CheckVersion(json, resources.material_version);
    if (json.Text(json.root, "source_manifest_sha256") != resources.source_manifest_sha256 ||
        json.Text(json.root, "catalog_sha256") != resources.catalog_sha256) {
        throw std::runtime_error("Next battle differs from the Player's fixed material or catalog identity");
    }
    auto paths = json.Array(json.root, "selected_paths");
    if (paths.empty()) throw std::runtime_error("Next battle has no prepared resource selection");
    for (auto* token : paths) {
        auto path = ResourcePath(json, token);
        if (!resources.paths.contains(path)) {
            throw std::runtime_error("Next battle requires a resource outside the running Player inventory: " + path);
        }
    }
    auto snapshot = PathFromUtf8(json.Text(json.root, "snapshot"));
    if (snapshot.is_relative()) snapshot = record.parent_path() / snapshot;
    auto result = ReadBattleConfiguration(runtime, snapshot);
    if (result.material_version != resources.material_version ||
        result.snapshot_sha256 != json.Text(json.root, "snapshot_sha256") ||
        result.config_sha256 != json.Text(json.root, "config_sha256") ||
        result.catalog_sha256 != resources.catalog_sha256 ||
        result.source_manifest_sha256 != resources.source_manifest_sha256) {
        throw std::runtime_error("Next battle snapshot does not match its preparation record");
    }
    return result;
}

static AxisSessionContext ReadAxisSession(JsonInput& json, const BattleConfiguration& battle) {
    json.CheckObjectSize(json.root, 3, "axis session start");
    auto* axis = json.Get(json.root, "axis");
    AxisSessionContext result;
    const auto executor = json.Text(axis, "executor");
    if (executor == "native-auto") {
        json.CheckObjectSize(axis, 6, "axis");
        result.executor = AxisExecutor::NativeAuto;
        result.auto_native_payload = json.ObjectJson(json.Get(axis, "native_auto"), "axis.native_auto");
    } else if (executor == "native-manual") {
        json.CheckObjectSize(axis, 5, "axis");
        result.executor = AxisExecutor::NativeManual;
    } else {
        throw std::runtime_error("Unknown axis executor");
    }
    result.attempt_id = json.Text(axis, "attempt_id");
    result.axis_sha256 = json.Text(axis, "axis_sha256");
    result.input_sha256 = json.Text(axis, "input_sha256");
    if (!AxisAttemptIdValid(result.attempt_id) || !ValidSha256(result.axis_sha256) ||
            !ValidSha256(result.input_sha256) || result.input_sha256 != battle.snapshot_sha256) {
        throw std::runtime_error("Axis attempt or prepared input identity mismatch");
    }
    for (auto* item : json.Array(axis, "actions", static_cast<std::int32_t>(AxisActionLimit))) {
        json.CheckObjectSize(item, 9, "axis.actions[]");
        if (json.Text(item, "kind") != "deploy") throw std::runtime_error("Axis action is not deploy");
        AxisAction action;
        action.action_id = json.Text(item, "action_id");
        action.frame = json.AxisInteger(item, "frame");
        action.seq = json.AxisInteger(item, "seq");
        const auto phase = json.Text(item, "phase");
        if (phase == "queue") action.phase = AxisPhase::Queue;
        else if (phase == "paused_ui") action.phase = AxisPhase::PausedUi;
        else throw std::runtime_error("Unknown axis phase");
        action.slot = static_cast<std::size_t>(json.AxisInteger(item, "slot"));
        const auto x = json.AxisInteger(item, "x");
        const auto y = json.AxisInteger(item, "y");
        if (x > static_cast<std::uint32_t>(std::numeric_limits<std::int32_t>::max()) ||
                y > static_cast<std::uint32_t>(std::numeric_limits<std::int32_t>::max())) {
            throw std::runtime_error("Axis position cannot be represented");
        }
        action.x = static_cast<std::int32_t>(x);
        action.y = static_cast<std::int32_t>(y);
        action.direction = json.Text(item, "direction");
        result.actions.push_back(std::move(action));
    }
    CheckAxisActions(result.actions, battle.operators.size());
    return result;
}

BattleConfiguration ReadPreparedBattle(il2cpp::Runtime& runtime, const std::filesystem::path& record,
                                      const PreparedResources& resources) {
    JsonInput json(runtime, ReadJson(record));
    const auto schema = json.Text(json.root, "schema");
    if (schema == "arkrogue-prepared-battle-v1") {
        return ReadPreparedBattleData(runtime, record, resources, json);
    }
    if (schema != "arkrogue-session-start-v1" && schema != "arkrogue-session-start-v2") {
        throw std::runtime_error("Unsupported prepared battle or session start schema");
    }
    const auto prepared = PathFromUtf8(json.Text(json.root, "prepared"));
    if (!prepared.is_absolute()) {
        throw std::runtime_error("Session preparation path must be absolute");
    }
    JsonInput prepared_json(runtime, ReadJson(prepared));
    auto result = ReadPreparedBattleData(runtime, prepared, resources, prepared_json);
    if (schema == "arkrogue-session-start-v2") {
        result.axis = ReadAxisSession(json, result);
        return result;
    }
    auto* run = json.Get(json.root, "run");
    OperationRecordContext context{json.Text(run, "account_id"),
        json.PositiveInteger64(run, "start"), json.Text(run, "theme"),
        json.Boolean(json.root, "use_record")};
    if (context.account_id.find_first_of("\r\n") != context.account_id.npos ||
            context.theme.find_first_of("\r\n") != context.theme.npos) {
        throw std::runtime_error("Session identity contains a line break");
    }
    if (context.theme != result.topic_id) {
        throw std::runtime_error("Operation record topic does not match the battle input");
    }
    result.operation_record = std::move(context);
    return result;
}
}  // namespace ark
