CC := $(shell command -v cc 2>/dev/null || command -v gcc 2>/dev/null || command -v clang 2>/dev/null || echo gcc)
CFLAGS ?= -O2 -Wall -Wextra -Werror -std=c11 -fPIC
LDFLAGS ?= -shared

TARGET := libmcu_bench_cycles.so

.PHONY: all clean

all: $(TARGET)

$(TARGET): mcu_bench_cycles.c qemu_plugin_abi.h
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ mcu_bench_cycles.c

clean:
	rm -f $(TARGET)
