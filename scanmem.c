/*
    Provide interfaces for front-ends.

    Copyright (C) 2006,2007,2009 Tavis Ormandy <taviso@sdf.lonestar.org>
    Copyright (C) 2009           Eli Dupree <elidupree@charter.net>
    Copyright (C) 2009-2013      WANG Lu <coolwanglu@gmail.com>
    Copyright (C) 2016           Sebastian Parschauer <s.parschauer@gmx.de>

    This file is part of libscanmem.

    This library is free software: you can redistribute it and/or modify
    it under the terms of the GNU Lesser General Public License as published
    by the Free Software Foundation; either version 3 of the License, or
    (at your option) any later version.

    This library is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Lesser General Public License for more details.

    You should have received a copy of the GNU Lesser General Public License
    along with this library.  If not, see <http://www.gnu.org/licenses/>.
*/

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "config.h"

#include <unistd.h>
#include <limits.h>
#include <stdio.h>
#include <sys/types.h>
#include <stdlib.h>
#include <signal.h>
#include <stdbool.h>

#include "scanmem.h"
#include "commands.h"
#include "handlers.h"
#include "matchpack.h"
#include "session.h"
#include "show_message.h"


void sm_printversion(FILE *outfd)
{
    fprintf(outfd, "libscanmem version %s\n", PACKAGE_VERSION);
}

/* option defaults that every session starts with */
#define DEFAULT_SCAN_DATA_TYPE ANYINTEGER
#define DEFAULT_REGION_SCAN_LEVEL REGION_HEAP_STACK_EXECUTABLE_BSS
#define DEFAULT_REGION_SCAN_START 0
#define DEFAULT_REGION_SCAN_STOP ULONG_MAX

/* global settings */
globals_t sm_globals = {
    0,                          /* exit flag */
    0,                          /* pid target */
    NULL,                       /* matches */
    0,                          /* match count */
    0,                          /* scan progress */
    false,                      /* stop flag */
    NULL,                       /* regions */
    NULL,                       /* commands */
    NULL,                       /* current_cmdline */
    sm_printversion,            /* printversion() pointer */
    /* options */
    {
        1,                      /* alignment */
        0,                      /* debug */
        0,                      /* backend */
        DEFAULT_SCAN_DATA_TYPE, /* scan_data_type */
        DEFAULT_REGION_SCAN_LEVEL, /* region_detail_level */
        1,                      /* dump_with_ascii */
        0,                      /* reverse_endianness */
        0,                      /* no_ptrace */
        DEFAULT_REGION_SCAN_START, /* region_scan_start */
        DEFAULT_REGION_SCAN_STOP,  /* region_scan_stop */
    }
};

/* Older undo steps are dropped once the history of a session exceeds this.
 * Compressed matches count with their compressed size. */
#define UNDO_MAX_BYTES ((size_t)256 << 20)

/* The state before a scan. The matches are either in `matches` or in `pack`.
 * Both are NULL if there was no scan before it. */
typedef struct undo_entry {
    matches_and_old_values_array *matches;
    match_pack_t *pack;         /* the same, but compressed */
    unsigned long num_matches;
    struct undo_entry *next;    /* the next older one */
} undo_entry_t;

struct sm_session {
    /* Copies of the `sm_globals` fields, outdated while the session is active */
    matches_and_old_values_array *matches;
    unsigned long num_matches;
    double scan_progress;
    list_t *regions;
    scan_data_type_t scan_data_type;
    region_scan_level_t region_scan_level;
    unsigned long region_scan_start;
    unsigned long region_scan_stop;

    undo_entry_t *undo;         /* newest first, always up to date */
    struct sm_session *next;
};

static sm_session_t default_session;
static sm_session_t *active_session = &default_session;
static sm_session_t *sessions = NULL;   /* all but the default one */
static bool undo_is_enabled = false;

static void session_save(sm_session_t *session)
{
    session->matches = sm_globals.matches;
    session->num_matches = sm_globals.num_matches;
    session->scan_progress = sm_globals.scan_progress;
    session->regions = sm_globals.regions;
    session->scan_data_type = sm_globals.options.scan_data_type;
    session->region_scan_level = sm_globals.options.region_scan_level;
    session->region_scan_start = sm_globals.options.region_scan_start;
    session->region_scan_stop = sm_globals.options.region_scan_stop;
}

static void session_load(const sm_session_t *session)
{
    sm_globals.matches = session->matches;
    sm_globals.num_matches = session->num_matches;
    sm_globals.scan_progress = session->scan_progress;
    sm_globals.regions = session->regions;
    sm_globals.options.scan_data_type = session->scan_data_type;
    sm_globals.options.region_scan_level = session->region_scan_level;
    sm_globals.options.region_scan_start = session->region_scan_start;
    sm_globals.options.region_scan_stop = session->region_scan_stop;
}

static void free_undo_entries(undo_entry_t *entry)
{
    while (entry) {
        undo_entry_t *next = entry->next;

        free(entry->matches);
        if (entry->pack) {
            match_pack_free(entry->pack);
        }
        free(entry);
        entry = next;
    }
}

/* free what a saved session holds, but not the session itself */
static void session_free_contents(sm_session_t *session)
{
    free(session->matches);
    session->matches = NULL;
    session->num_matches = 0;
    session->scan_progress = 0;

    l_destroy(session->regions);
    session->regions = NULL;

    free_undo_entries(session->undo);
    session->undo = NULL;
}

sm_session_t *sm_session_new(void)
{
    sm_session_t *session = calloc(1, sizeof(*session));

    if (session == NULL) {
        return NULL;
    }

    /* scans expect a list, even if it is empty */
    if ((session->regions = l_init()) == NULL) {
        free(session);
        return NULL;
    }
    session->scan_data_type = DEFAULT_SCAN_DATA_TYPE;
    session->region_scan_level = DEFAULT_REGION_SCAN_LEVEL;
    session->region_scan_start = DEFAULT_REGION_SCAN_START;
    session->region_scan_stop = DEFAULT_REGION_SCAN_STOP;

    session->next = sessions;
    sessions = session;

    return session;
}

bool sm_session_select(sm_session_t *session)
{
    const sm_session_t *known;

    if (session == NULL)
        session = &default_session;

    for (known = sessions; known && known != session; known = known->next)
        ;
    if (known == NULL && session != &default_session)
        return false;

    if (session != active_session) {
        session_save(active_session);
        session_load(session);
        active_session = session;
    }

    return true;
}

bool sm_session_free(sm_session_t *session)
{
    sm_session_t **link;

    if (session == NULL || session == active_session)
        return false;

    for (link = &sessions; *link; link = &(*link)->next) {
        if (*link == session) {
            *link = session->next;
            session_free_contents(session);
            free(session);
            return true;
        }
    }

    return false;
}

bool undo_enabled(void)
{
    return undo_is_enabled;
}

static size_t undo_entry_bytes(const undo_entry_t *entry)
{
    if (entry->pack) {
        return match_pack_size(entry->pack);
    }

    return entry->matches ? entry->matches->bytes_allocated : 0;
}

/* Keep the newest entry in any case and as many older ones as the limit allows */
static void undo_apply_limit(void)
{
    undo_entry_t *entry = active_session->undo;
    size_t total_bytes = undo_entry_bytes(entry);

    for ( ; entry->next; entry = entry->next) {
        total_bytes += undo_entry_bytes(entry->next);

        if (total_bytes > UNDO_MAX_BYTES) {
            free_undo_entries(entry->next);
            entry->next = NULL;
            break;
        }
    }
}

bool undo_push(globals_t *vars)
{
    undo_entry_t *entry = malloc(sizeof(*entry));

    if (entry == NULL)
        return false;

    entry->matches = vars->matches;
    entry->pack = NULL;
    entry->num_matches = vars->num_matches;
    entry->next = active_session->undo;
    active_session->undo = entry;

    vars->matches = NULL;
    vars->num_matches = 0;

    return true;
}

void undo_read_start(void)
{
    undo_entry_t *entry = active_session->undo;

    if ((entry->pack = match_pack_start(entry->matches)) != NULL)
        /* It belongs to the pack now. */
        entry->matches = NULL;
    else
        undo_apply_limit();
}

void undo_read_until(const void *position)
{
    undo_entry_t *entry = active_session->undo;

    if (entry->pack) {
        match_pack_advance(entry->pack, position);

        /* Make room as early as possible; not only at the end of the scan. */
        undo_apply_limit();
    }
}

void undo_read_end(void)
{
    undo_entry_t *entry = active_session->undo;

    if (entry->pack) {
        match_pack_finish(entry->pack);
    }

    undo_apply_limit();
}

bool undo_pop(globals_t *vars)
{
    undo_entry_t *entry = active_session->undo;

    if (entry == NULL) {
        return false;
    }

    if (entry->pack) {
        matches_and_old_values_array *matches = match_pack_restore(entry->pack, &vars->matches);

        if (matches == NULL) {
            show_error("could not allocate match array\n");
            return false;
        }
        vars->matches = matches;
    } else {
        free(vars->matches);
        vars->matches = entry->matches;
    }
    vars->num_matches = entry->num_matches;
    vars->scan_progress = vars->matches ? MAX_PROGRESS : 0;

    active_session->undo = entry->next;
    free(entry);

    return true;
}

void undo_clear(void)
{
    free_undo_entries(active_session->undo);
    active_session->undo = NULL;
}

void sm_set_undo_enabled(bool enabled)
{
    undo_is_enabled = enabled;

    /* Without undo the matches are changed in place so that a history
       which is kept would miss steps once undo is turned on again */
    if (!enabled) {
        sm_session_t *session;

        free_undo_entries(default_session.undo);
        default_session.undo = NULL;
        for (session = sessions; session; session = session->next) {
            free_undo_entries(session->undo);
            session->undo = NULL;
        }
    }
}

size_t sm_get_undo_count(void)
{
    const undo_entry_t *entry;
    size_t count = 0;

    for (entry = active_session->undo; entry; entry = entry->next) {
        ++count;
    }

    return count;
}

bool sm_undo_scan(void)
{
    return undo_pop(&sm_globals);
}

bool sm_is_scanned(void)
{
    return sm_globals.matches != NULL;
}

void sm_read_scanned_values(size_t count, const uint64_t *addresses, const size_t *lengths,
                            uint8_t *values, bool *found)
{
    matches_and_old_values_swath *swath = sm_globals.matches ? sm_globals.matches->swaths : NULL;

    for (size_t i = 0; i < count; values += lengths[i], i++) {
        uintptr_t start;
        size_t index;

        found[i] = false;

        /* Go on to the swath with this address. The last one has no bytes. */
        while (swath && swath->number_of_bytes &&
               addresses[i] >= (uintptr_t)swath->first_byte_in_child + swath->number_of_bytes)
            swath = local_address_beyond_last_element(swath);
        if (swath == NULL || swath->number_of_bytes == 0)
            continue;

        start = (uintptr_t)swath->first_byte_in_child;
        if (addresses[i] < start)
            continue;
        index = addresses[i] - start;
        if (lengths[i] > swath->number_of_bytes - index)
            continue;

        for (size_t j = 0; j < lengths[i]; j++)
            values[j] = swath->data[index + j].old_value;
        found[i] = true;
    }
}

size_t sm_get_region_read_states(size_t count, uint8_t *states)
{
    size_t i = 0;

    for (element_t *np = sm_globals.regions->head; np && i < count; np = np->next, i++)
        states[i] = ((const region_t *)np->data)->read_state;
    return sm_globals.regions->size;
}

/* signal handler - use async-signal safe functions ONLY! */
static void sighandler(int n)
{
    const char err_msg[] = "error: \nKilled by signal ";
    const char msg_end[] = ".\n";
    char num_str[4] = {0};
    ssize_t num_size;
    ssize_t wbytes;

    wbytes = write(STDERR_FILENO, err_msg, sizeof(err_msg) - 1);
    if (wbytes != sizeof(err_msg) - 1)
        goto out;
    /* manual int to str conversion */
    if (n < 10) {
        num_str[0] = (char) (0x30 + n);
        num_size = 1;
    } else if (n >= 100) {
        goto out;
    } else {
        num_str[0] = (char) (0x30 + n / 10);
        num_str[1] = (char) (0x30 + n % 10);
        num_size = 2;
    }
    wbytes = write(STDERR_FILENO, num_str, num_size);
    if (wbytes != num_size)
        goto out;
    wbytes = write(STDERR_FILENO, msg_end, sizeof(msg_end) - 1);
    if (wbytes != sizeof(msg_end) - 1)
        goto out;
out:
    _exit(EXIT_FAILURE);   /* also detaches from tracee */
}


bool sm_init(void)
{
    globals_t *vars = &sm_globals;

    /* before attaching to target, install signal handler to detach on error */
    if (vars->options.debug == 0) /* in debug mode, let it crash and see the core dump */
    {
        (void) signal(SIGHUP, sighandler);
        (void) signal(SIGINT, sighandler);
        (void) signal(SIGSEGV, sighandler);
        (void) signal(SIGABRT, sighandler);
        (void) signal(SIGILL, sighandler);
        (void) signal(SIGFPE, sighandler);
        (void) signal(SIGTERM, sighandler);
    }

    /* linked list of commands and function pointers to their handlers */
    if ((vars->commands = l_init()) == NULL) {
        show_error("sorry, there was a memory allocation error.\n");
        return false;
    }

    /* NULL shortdoc means don't display this command in `help` listing */
    sm_registercommand("set", handler__set, vars->commands, SET_SHRTDOC,
                       SET_LONGDOC, NULL);
    sm_registercommand("list", handler__list, vars->commands, LIST_SHRTDOC,
                       LIST_LONGDOC, NULL);
    sm_registercommand("delete", handler__delete, vars->commands, DELETE_SHRTDOC,
                       DELETE_LONGDOC, NULL);
    sm_registercommand("reset", handler__reset, vars->commands, RESET_SHRTDOC,
                       RESET_LONGDOC, NULL);
    sm_registercommand("pid", handler__pid, vars->commands, PID_SHRTDOC,
                       PID_LONGDOC, NULL);
    sm_registercommand("snapshot", handler__snapshot, vars->commands,
                       SNAPSHOT_SHRTDOC, SNAPSHOT_LONGDOC, NULL);
    sm_registercommand("dregion", handler__dregion, vars->commands,
                       DREGION_SHRTDOC, DREGION_LONGDOC, NULL);
    sm_registercommand("dregions", handler__dregion, vars->commands,
                       NULL, DREGION_LONGDOC, NULL);
    sm_registercommand("lregions", handler__lregions, vars->commands,
                       LREGIONS_SHRTDOC, LREGIONS_LONGDOC, NULL);
    sm_registercommand("version", handler__version, vars->commands,
                       VERSION_SHRTDOC, VERSION_LONGDOC, NULL);
    sm_registercommand("=", handler__operators, vars->commands, NOTCHANGED_SHRTDOC,
                       NOTCHANGED_LONGDOC, NULL);
    sm_registercommand("!=", handler__operators, vars->commands, CHANGED_SHRTDOC,
                       CHANGED_LONGDOC, NULL);
    sm_registercommand("<", handler__operators, vars->commands, LESSTHAN_SHRTDOC,
                       LESSTHAN_LONGDOC, NULL);
    sm_registercommand(">", handler__operators, vars->commands, GREATERTHAN_SHRTDOC,
                       GREATERTHAN_LONGDOC, NULL);
    sm_registercommand("+", handler__operators, vars->commands, INCREASED_SHRTDOC,
                       INCREASED_LONGDOC, NULL);
    sm_registercommand("-", handler__operators, vars->commands, DECREASED_SHRTDOC,
                       DECREASED_LONGDOC, NULL);
    sm_registercommand("\"", handler__string, vars->commands, STRING_SHRTDOC,
                       STRING_LONGDOC, NULL);
    sm_registercommand("update", handler__update, vars->commands, UPDATE_SHRTDOC,
                       UPDATE_LONGDOC, NULL);
    sm_registercommand("exit", handler__exit, vars->commands, EXIT_SHRTDOC,
                       EXIT_LONGDOC, NULL);
    sm_registercommand("quit", handler__exit, vars->commands, NULL,
                       EXIT_LONGDOC, NULL);
    sm_registercommand("q", handler__exit, vars->commands, NULL,
                       EXIT_LONGDOC, NULL);
    sm_registercommand("help", handler__help, vars->commands, HELP_SHRTDOC,
                       HELP_LONGDOC, HELP_COMPLETE);
    sm_registercommand("shell", handler__shell, vars->commands, SHELL_SHRTDOC,
                       SHELL_LONGDOC, NULL);
    sm_registercommand("!", handler__shell, vars->commands, NULL, SHELL_LONGDOC,
                       NULL);
    sm_registercommand("watch", handler__watch, vars->commands, WATCH_SHRTDOC,
                       WATCH_LONGDOC, NULL);
    sm_registercommand("show", handler__show, vars->commands, SHOW_SHRTDOC,
                       SHOW_LONGDOC, SHOW_COMPLETE);
    sm_registercommand("dump", handler__dump, vars->commands, DUMP_SHRTDOC,
                       DUMP_LONGDOC, NULL);
    sm_registercommand("write", handler__write, vars->commands, WRITE_SHRTDOC,
                       WRITE_LONGDOC, WRITE_COMPLETE);
    sm_registercommand("option", handler__option, vars->commands, OPTION_SHRTDOC,
                       OPTION_LONGDOC, OPTION_COMPLETE);

    /* commands beginning with __ have special meaning */
    sm_registercommand("__eof", handler__eof, vars->commands, NULL, NULL, NULL);

    /* special value NULL means no other matches */
    sm_registercommand(NULL, handler__default, vars->commands, DEFAULT_SHRTDOC,
                       DEFAULT_LONGDOC, NULL);

    return true;
}

void sm_cleanup(void)
{
    /* free any allocated memory used */
    if (sm_globals.commands)
        sm_free_all_completions(sm_globals.commands);
    l_destroy(sm_globals.commands);
    sm_globals.commands = NULL;

    /* free the matches, regions and undo history of every session */
    sm_session_select(NULL);
    while (sessions)
        sm_session_free(sessions);
    session_save(&default_session);
    session_free_contents(&default_session);
    session_load(&default_session);

    /* attempt to detach just in case */
    sm_detach(sm_globals.target);
}

/* for front-ends */
void sm_set_backend(void)
{
    sm_globals.options.backend = 1;
}

void sm_backend_exec_cmd(const char *commandline)
{
    sm_execcommand(&sm_globals, commandline);
    fflush(stdout);
    fflush(stderr);
}

unsigned long sm_get_num_matches(void)
{
    return sm_globals.num_matches;
}

const char *sm_get_version(void)
{
    return PACKAGE_VERSION;
}

double sm_get_scan_progress(void)
{
    return sm_globals.scan_progress;
}

void sm_set_stop_flag(bool stop_flag)
{
    sm_globals.stop_flag = stop_flag;
}
