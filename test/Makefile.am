TESTS = matchpack_test scanfilter_test session_test sm_test.sh
EXTRA_DIST = sm_test.sh
check_PROGRAMS = memfake matchpack_test scanfilter_test
# Built by a plain `make` too, such that it gets the same CFLAGS as the library,
# e.g. for a sanitizer, even if `make check` is run without them
noinst_PROGRAMS = session_test

memfake_SOURCES = memfake.c
memfake_CFLAGS = -std=gnu99 -Wall

# This includes matchpack.c, because the library does not export its functions
matchpack_test_SOURCES = matchpack_test.c
matchpack_test_CFLAGS = -std=gnu99 -Wall
matchpack_test_CPPFLAGS = -I$(top_srcdir)
matchpack_test_LDADD = ../libutil.la $(LZ4_LIBS)

# This includes scanfilter.c for the same reason
scanfilter_test_SOURCES = scanfilter_test.c
scanfilter_test_CFLAGS = -std=gnu99 -Wall
scanfilter_test_CPPFLAGS = -I$(top_srcdir)
scanfilter_test_LDADD = ../libutil.la

session_test_SOURCES = session_test.c
session_test_CFLAGS = -std=gnu99 -Wall
session_test_CPPFLAGS = -I$(top_srcdir)
session_test_LDADD = ../libscanmem.la
