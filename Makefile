PS5_PAYLOAD_SDK ?= /opt/ps5-payload-sdk
VERSION ?= 2.0.9

PS5_CC := $(PS5_PAYLOAD_SDK)/bin/prospero-clang
PS5_INCDIR := $(PS5_PAYLOAD_SDK)/target/include
PS5_LIBDIR := $(PS5_PAYLOAD_SDK)/target/lib

CFLAGS := -O2 -Wall -fno-omit-frame-pointer -D_BSD_SOURCE -std=gnu11 -Isrc -I$(PS5_INCDIR) -DPM_VERSION=\"$(VERSION)\"
SQLITE_FLAGS := -DSQLITE_OMIT_LOAD_EXTENSION -DSQLITE_THREADSAFE=0 -DSQLITE_OMIT_WAL -w
LDFLAGS := -L$(PS5_LIBDIR)
LIBS := -lkernel_sys -lkernel -lSceSystemService -lSceUserService -lSceFsInternalForVsh -lSceRegMgr -lSceNet -lSceSsl -lSceHttp2
CMP_SRCS := $(wildcard src/CMP/*.c)
PREVIEW_DIR ?= /tmp/pmanager-ui-preview
PREVIEW_PORT ?= 8082

all: pmanager.elf

.DELETE_ON_ERROR:

src/ui.h: src/ui.html Makefile
	@set -e; \
	ui_tmp=$$(mktemp); \
	trap 'rm -f "$$ui_tmp"' EXIT HUP INT TERM; \
	sed 's/__VERSION__/v$(VERSION)/g' $< > "$$ui_tmp"; \
	xxd -i -n src_ui_html "$$ui_tmp" > $@

src/sqlite3.o: src/sqlite3.c
	$(PS5_CC) -O2 -D_BSD_SOURCE -std=gnu11 -I$(PS5_INCDIR) $(SQLITE_FLAGS) -c -o $@ $<

src/miniz_tinfl.o: src/miniz_tinfl.c
	$(PS5_CC) -O2 -D_BSD_SOURCE -std=gnu11 -Isrc -I$(PS5_INCDIR) -w -c -o $@ $<

pmanager.elf: src/main.c src/sfo_account.h src/ui.h src/sqlite3.o src/miniz_tinfl.o $(CMP_SRCS)
	$(PS5_CC) $(CFLAGS) $(LDFLAGS) -o $@ src/main.c src/miniz_tinfl.o src/sqlite3.o $(CMP_SRCS) $(LIBS)

clean:
	rm -f pmanager.elf src/ui.h src/sqlite3.o src/miniz_tinfl.o src/_ui_tmp.html

ui-preview: src/ui.html
	mkdir -p $(PREVIEW_DIR)
	sed 's/__VERSION__/local-preview/g' src/ui.html > $(PREVIEW_DIR)/index.html
	@echo "UI preview: http://127.0.0.1:$(PREVIEW_PORT)/"
	cd $(PREVIEW_DIR) && python3 -m http.server $(PREVIEW_PORT) --bind 0.0.0.0

# Backend tests; needs gcc, xxd, python3 and bubblewrap.
test:
	tests/backend/run.sh

.PHONY: all clean ui-preview test
