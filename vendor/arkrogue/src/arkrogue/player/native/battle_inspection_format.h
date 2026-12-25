#pragma once
#include <iomanip>
#include <locale>
#include <sstream>

namespace ark::inspection_format {
inline std::string Number(float value, int precision = 2) {
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::fixed << std::setprecision(precision) << value;
    auto result = out.str();
    if (precision) {
        while (result.back() == '0') result.pop_back();
        if (result.back() == '.') result.pop_back();
    }
    return result == "-0" ? "0" : result;
}

}  // namespace ark::inspection_format
