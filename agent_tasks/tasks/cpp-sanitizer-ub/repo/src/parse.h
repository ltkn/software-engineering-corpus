#pragma once
#include <optional>
#include <string>
#include <vector>

std::optional<std::vector<long long>> parse_csv_numbers(const std::string& text);
