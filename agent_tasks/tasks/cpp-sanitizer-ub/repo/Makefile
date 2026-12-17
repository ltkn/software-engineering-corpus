CXX ?= g++
CXXFLAGS ?= -std=c++20 -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -I src

all: test/test_parse

test/test_parse: src/parse.cpp test/test_parse.cpp src/parse.h
	$(CXX) $(CXXFLAGS) src/parse.cpp test/test_parse.cpp -o $@

test: test/test_parse
	./test/test_parse

clean:
	rm -f test/test_parse

.PHONY: all test clean
