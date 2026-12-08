CC := $(shell command -v cc 2>/dev/null || command -v gcc 2>/dev/null || command -v clang 2>/dev/null || echo gcc)
UNAME_S := $(shell uname -s)
QEMU ?= qemu-system-arm
QEMU_MAJOR := $(shell $(QEMU) --version 2>/dev/null | sed -n 's/.*version \([0-9][0-9]*\)\..*/\1/p' | head -n 1)
ifeq ($(QEMU_PLUGIN_VERSION),)
ifneq ($(QEMU_MAJOR),)
QEMU_PLUGIN_VERSION := $(shell [ "$(QEMU_MAJOR)" -ge 9 ] && echo 2 || echo 1)
else
QEMU_PLUGIN_VERSION := 1
endif
endif
CFLAGS ?= -O2 -Wall -Wextra -Werror -std=c11 -fPIC -DMCU_BENCH_QEMU_PLUGIN_VERSION=$(QEMU_PLUGIN_VERSION)
ifeq ($(UNAME_S),Darwin)
LDFLAGS ?= -shared -undefined dynamic_lookup
else
LDFLAGS ?= -shared
endif

TARGET := libmcu_bench_cycles.so

.PHONY: all clean

all: $(TARGET)

$(TARGET): mcu_bench_cycles.c qemu_plugin_abi.h
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ mcu_bench_cycles.c

clean:
	rm -f $(TARGET)
