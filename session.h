/*
    Internal helpers for the scan sessions and their undo history.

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

#ifndef SESSION_H
#define SESSION_H

#include <stdbool.h>

#include "scanmem.h"

#define MAX_PROGRESS (1.0)  /* 100% */

/* All of these work on the history of the active session */

/* is scan undo turned on? */
bool undo_enabled(void);

/* Move the current matches to the history, leaving `vars` without any.
   Returns false, with the matches untouched, if memory ran out. */
bool undo_push(globals_t *vars);

/* For a scan that reads the matches it has just pushed: compress them in the
   background while it goes on. undo_read_until() tells that nothing before
   `position` will be read any more. undo_read_end() has to follow in any case,
   before anything else is done with the history. */
void undo_read_start(void);
void undo_read_until(const void *position);
void undo_read_end(void);

/* Replace the current matches with the newest ones in the history.
   Returns false, with nothing changed, if the history is empty or memory ran out. */
bool undo_pop(globals_t *vars);

/* Drop the whole history */
void undo_clear(void);

#endif /* SESSION_H */
