#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <filesystem>
#include <memory>
#include <string_view>

namespace ark {

struct DevChannelOptions;

void PlayerLog(HANDLE log, std::string_view message);
void SetStartupClock(ULONGLONG started_ms);
void StartupTiming(HANDLE log, std::string_view stage, ULONGLONG started_ms,
                   std::string_view details = {});

// 在 UnityMain 之前安装，在其返回之后移除；只接管独立 Player 的场景入口。
class PlayerSession final {
public:
    PlayerSession(HMODULE game, HMODULE engine, HANDLE log,
                  const std::filesystem::path& data_directory,
                  const std::filesystem::path& configuration_path,
                  const std::filesystem::path& records_directory,
                  const DevChannelOptions& dev_options);
    ~PlayerSession();
    PlayerSession(const PlayerSession&) = delete;
    PlayerSession& operator=(const PlayerSession&) = delete;
    void Install();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace ark
