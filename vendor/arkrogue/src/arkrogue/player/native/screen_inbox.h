#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <array>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>

namespace ark {

// One local message and one reply per connection, just like CallNamedPipe.
// Only the Unity thread dispatches commands. The kernel can signal a completed
// read, write or disconnect while that thread is waiting for a held step.
template<DWORD Capacity, ULONGLONG IdleMs>
class ScreenInbox final {
    enum class Phase { Connect, Read, Discard, Reply, Write, Drain };
    Phase phase_ = Phase::Connect;
    HANDLE pipe_ = INVALID_HANDLE_VALUE;
    OVERLAPPED io_{};
    bool pending_ = false;
    ULONGLONG since_ = 0;
    std::array<char, Capacity> request_;
    std::string response_;

    void Cancel() noexcept {
        if (!pending_) return;
        CancelIoEx(pipe_, &io_);
        DWORD ignored = 0;
        // Never reuse an OVERLAPPED or its buffers until cancellation completes.
        GetOverlappedResult(pipe_, &io_, &ignored, TRUE);
        pending_ = false;
    }

    void Disconnect() noexcept {
        Cancel();
        DisconnectNamedPipe(pipe_);
        phase_ = Phase::Connect;
    }

    DWORD Transfer(DWORD& size) {
        if (pending_) {
            if (GetOverlappedResult(pipe_, &io_, &size, FALSE)) {
                pending_ = false;
                return ERROR_SUCCESS;
            }
            const DWORD code = GetLastError();
            pending_ = code == ERROR_IO_INCOMPLETE;
            return pending_ ? ERROR_IO_PENDING : code;
        }

        const HANDLE event = io_.hEvent;
        io_ = {};
        io_.hEvent = event;
        ResetEvent(event);
        BOOL ok;
        if (phase_ == Phase::Connect)
            ok = ConnectNamedPipe(pipe_, &io_);
        else if (phase_ == Phase::Write)
            ok = WriteFile(pipe_, response_.data(), static_cast<DWORD>(response_.size()), &size, &io_);
        else
            ok = ReadFile(pipe_, request_.data(), static_cast<DWORD>(request_.size()), &size, &io_);
        if (ok) return ERROR_SUCCESS;
        const DWORD code = GetLastError();
        pending_ = code == ERROR_IO_PENDING;
        if (phase_ == Phase::Connect && code == ERROR_PIPE_CONNECTED) return ERROR_SUCCESS;
        return code;
    }

public:
    explicit ScreenInbox(HANDLE pipe) : pipe_(pipe) {
        io_.hEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        if (!io_.hEvent) throw std::runtime_error("Cannot create screening pipe event");
    }
    ScreenInbox(const ScreenInbox&) = delete;
    ScreenInbox& operator=(const ScreenInbox&) = delete;
    ~ScreenInbox() {
        Cancel();
        CloseHandle(io_.hEvent);
    }

    // A synchronous transition has already completed and needs a single
    // follow-up poll. A pending operation instead waits on its real event.
    HANDLE ReadyEvent() const noexcept { return pending_ ? io_.hEvent : nullptr; }

    bool NeedsPoll() const noexcept { return !pending_ && phase_ != Phase::Reply; }

    void Reply(std::string message) {
        if (phase_ != Phase::Reply) throw std::runtime_error("Unexpected screen reply");
        response_ = std::move(message);
        phase_ = Phase::Write;
        since_ = GetTickCount64();
        // Start the write before returning to Unity (including terminal steps).
        Advance();
    }

    std::optional<std::string_view> Advance() {
        // Limit transitions even for a client repeatedly opening and closing.
        for (int transition = 0; transition < 5 && phase_ != Phase::Reply; ++transition) {
            DWORD size = 0;
            const auto code = Transfer(size);
            if (code == ERROR_IO_PENDING) {
                if (phase_ != Phase::Connect && GetTickCount64() - since_ >= IdleMs)
                    Disconnect();
                return {};
            }
            if (phase_ == Phase::Drain || code == ERROR_BROKEN_PIPE ||
                code == ERROR_NO_DATA || code == ERROR_PIPE_NOT_CONNECTED) {
                // A second request on this connection is never dispatched.
                Disconnect();
                return {};
            }
            if (phase_ == Phase::Read || phase_ == Phase::Discard) {
                // A message may span several pipe reads. Consume its tail before
                // replying so Drain never treats it as a second command.
                if (code == ERROR_MORE_DATA) {
                    if (GetTickCount64() - since_ >= IdleMs) {
                        Disconnect();
                        return {};
                    }
                    phase_ = Phase::Discard;
                    continue;
                }
                if (phase_ == Phase::Discard && code == ERROR_SUCCESS) {
                    phase_ = Phase::Reply;
                    return std::string_view{};  // over-limit marker, never parse a prefix
                }
            }
            if (code != ERROR_SUCCESS) {
                Disconnect();
                throw std::runtime_error("Screen pipe transfer failed: " + std::to_string(code));
            }
            if (phase_ == Phase::Connect) {
                since_ = GetTickCount64();
                phase_ = Phase::Read;
            } else if (phase_ == Phase::Read) {
                phase_ = Phase::Reply;
                return std::string_view(request_.data(), size);
            } else {
                if (size != response_.size()) {
                    Disconnect();
                    throw std::runtime_error("Incomplete screen reply");
                }
                phase_ = Phase::Drain;
                since_ = GetTickCount64();
            }
        }
        return {};
    }
};

}  // namespace ark
