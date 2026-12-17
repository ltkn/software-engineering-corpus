#include "parse.h"
#include <cctype>

std::optional<std::vector<long long>> parse_csv_numbers(const std::string& text) {
    std::vector<long long> out;
    std::size_t i = 0;
    while (i < text.size()) {
        while (i < text.size() && (text[i] == ' ' || text[i] == '\t')) ++i;
        if (i >= text.size()) break;
        if (text[i] == ',') return std::nullopt;
        std::size_t start = i;
        if (text[i] == '-' || text[i] == '+') ++i;
        while (i < text.size() && std::isdigit(static_cast<unsigned char>(text[i]))) ++i;
        if (i == start || (i == start + 1 && (text[start] == '-' || text[start] == '+'))) return std::nullopt;
        try { out.push_back(std::stoll(text.substr(start, i - start))); }
        catch (...) { return std::nullopt; }
        while (i < text.size() && (text[i] == ' ' || text[i] == '\t')) ++i;
        if (i >= text.size()) break;
        if (text[i] != ',') return std::nullopt;
        ++i;
        if (i >= text.size()) return std::nullopt;
    }
    if (!out.empty() && text.back() == ',') return std::nullopt;
    return out;
}
