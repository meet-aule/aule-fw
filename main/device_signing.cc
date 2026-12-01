#include "device_signing.h"

#include <cJSON.h>

#include <algorithm>
#include <charconv>
#include <cmath>
#include <memory>

namespace device_signing {

namespace {

struct JsonDeleter {
    void operator()(cJSON* item) const { cJSON_Delete(item); }
};
using Json = std::unique_ptr<cJSON, JsonDeleter>;

std::string Print(cJSON* root) {
    char* printed = cJSON_PrintUnformatted(root);
    if (printed == nullptr) {
        return {};
    }
    std::string text(printed);
    cJSON_free(printed);
    return text;
}

// The bridge's own limit for a bearer token.
constexpr size_t kMaxTokenLength = 4096;

// A session lasts at most this long whatever the server says; a larger value would be
// a malformed answer, not a longer session.
constexpr int kMaxSessionSeconds = 24 * 60 * 60;

bool IsBase64UrlChar(char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' ||
           c == '_';
}

int ParseRetryAfter(std::string_view header) {
    while (!header.empty() && header.front() == ' ') {
        header.remove_prefix(1);
    }
    while (!header.empty() && header.back() == ' ') {
        header.remove_suffix(1);
    }
    int seconds = 0;
    auto [end, error] = std::from_chars(header.data(), header.data() + header.size(), seconds);
    if (header.empty() || error != std::errc() || end != header.data() + header.size() ||
        seconds < 0) {
        return 0;  // An HTTP date or garbage: the caller uses its own back-off.
    }
    return std::min(seconds, 3600);
}

}  // namespace

std::string HexLower(const uint8_t* data, size_t length) {
    static constexpr char kDigits[] = "0123456789abcdef";
    std::string hex;
    hex.reserve(length * 2);
    for (size_t i = 0; i < length; ++i) {
        hex.push_back(kDigits[data[i] >> 4]);
        hex.push_back(kDigits[data[i] & 0x0f]);
    }
    return hex;
}

std::string SessionMessage(std::string_view serial, int64_t unix_seconds) {
    std::string message = "session:";
    message.append(serial);
    message.push_back(':');
    message.append(std::to_string(unix_seconds));
    return message;
}

std::string ActivationRequestBody(std::string_view serial, std::string_view challenge,
                                  std::string_view hmac_hex) {
    Json root(cJSON_CreateObject());
    if (!root) {
        return {};
    }
    cJSON_AddStringToObject(root.get(), "algorithm", "hmac-sha256");
    cJSON_AddStringToObject(root.get(), "serial_number", std::string(serial).c_str());
    cJSON_AddStringToObject(root.get(), "challenge", std::string(challenge).c_str());
    cJSON_AddStringToObject(root.get(), "hmac", std::string(hmac_hex).c_str());
    return Print(root.get());
}

std::string SessionRequestBody(std::string_view serial, int64_t unix_seconds,
                               std::string_view hmac_hex) {
    Json root(cJSON_CreateObject());
    if (!root) {
        return {};
    }
    cJSON_AddStringToObject(root.get(), "serial_number", std::string(serial).c_str());
    // Unix seconds fit a double exactly; cJSON prints integral values without a fraction.
    cJSON_AddNumberToObject(root.get(), "timestamp", static_cast<double>(unix_seconds));
    cJSON_AddStringToObject(root.get(), "hmac", std::string(hmac_hex).c_str());
    return Print(root.get());
}

std::string RouteUrl(std::string_view check_in_url, std::string_view route) {
    std::string url(check_in_url);
    if (url.empty() || url.back() != '/') {
        url.push_back('/');
    }
    url.append(route);
    return url;
}

int64_t NextTimestamp(int64_t clock_seconds, int64_t last_signed) {
    return std::max(clock_seconds, last_signed + 1);
}

bool IsRoomToken(std::string_view token) {
    if (token.empty() || token.size() > kMaxTokenLength) {
        return false;
    }
    int dots = 0;
    char previous = '.';
    for (char c : token) {
        if (c == '.') {
            if (previous == '.') {
                return false;  // empty part
            }
            ++dots;
        } else if (!IsBase64UrlChar(c)) {
            return false;
        }
        previous = c;
    }
    return dots == 2 && previous != '.';
}

SessionAnswer ParseSessionAnswer(int status, const std::string& body,
                                 std::string_view retry_after_header) {
    SessionAnswer answer;
    switch (status) {
        case 200:
        case 201:
            break;
        case 402:
            answer.outcome = SessionOutcome::kNoSessionLeft;
            return answer;
        case 403:
            answer.outcome = SessionOutcome::kRefused;
            return answer;
        case 409:
            answer.outcome = SessionOutcome::kNotLinked;
            return answer;
        case 429:
        case 503:
            answer.outcome = SessionOutcome::kBusy;
            answer.retry_after_seconds = ParseRetryAfter(retry_after_header);
            return answer;
        default:
            answer.outcome = SessionOutcome::kFailed;
            return answer;
    }

    Json root(cJSON_ParseWithLength(body.data(), body.size()));
    if (!root || !cJSON_IsObject(root.get())) {
        return answer;
    }
    const cJSON* token = cJSON_GetObjectItemCaseSensitive(root.get(), "token");
    const cJSON* expires = cJSON_GetObjectItemCaseSensitive(root.get(), "expiresInSeconds");
    if (!cJSON_IsString(token) || !IsRoomToken(token->valuestring) || !cJSON_IsNumber(expires)) {
        return answer;
    }
    const double seconds = expires->valuedouble;
    if (!std::isfinite(seconds) || seconds < 1 || seconds > kMaxSessionSeconds ||
        seconds != std::floor(seconds)) {
        return answer;
    }
    answer.outcome = SessionOutcome::kOpened;
    answer.token = token->valuestring;
    answer.expires_in_seconds = static_cast<int>(seconds);
    return answer;
}

}  // namespace device_signing
