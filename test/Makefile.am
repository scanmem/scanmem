TESTS = session_test sm_test.sh
EXTRA_DIST = sm_test.sh
check_PROGRAMS = memfake
# Built by a plain `make` too, such that it gets the same CFLAGS as the library,
# e.g. for a sanitizer, even if `make check` is run without them
noinst_PROGRAMS = session_test

memfake_SOURCES = memfake.c
memfake_CFLAGS = -std=gnu99 -Wall

session_test_SOURCES = session_test.c
session_test_CFLAGS = -std=gnu99 -Wall
session_test_CPPFLAGS = -I$(top_srcdir)
session_test_LDADD = ../libscanmem.la
