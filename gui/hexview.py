"""
    HexView: memory editor with hex and ascii output

    Extended by Wang Lu and Sebastian Parschauer
    * Added editing and cursor moving stuff
    * Port to GTK 3
    Copyright (C) 2010,2011,2013 WANG Lu <coolwanglu@gmail.com>
    Copyright (C) 2015 Sebastian Parschauer <s.parschauer@gmx.de>

    First version
    Copyright (C) 2008, 2009 Adriano Monteiro Marques
    Author: Francesco Piccinno <stack.box@gmail.com>

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""

import struct

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk
from gi.repository import Gdk
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Pango

import misc

FONT = 'Monospace 10'
# The width of a character in relation to the font size, as in Courier New. Most
# monospaced fonts have the same width, for the others the letter spacing is adjusted.
CHAR_WIDTH = 0.6
BYTES_PER_ROW = 16
MARGIN = 4 # in pixels, on the left and right
MIN_ROWS = 5
MAX_COPY_SIZE = 1024 * 1024 # in bytes

# display type -> bytes per cell, characters per cell, struct format
# The cells of a row and the spaces after them always have BYTES_PER_ROW * 3 characters
DISPLAY_TYPES = {'byte': (1, 2, 'B'),
                 'int32': (4, 11, 'i'), 'float32': (4, 11, 'f'),
                 'int64': (8, 23, 'q'), 'float64': (8, 23, 'd')}
HEX_WIDTH = BYTES_PER_ROW * 3

# (on a light background, on a dark one)
ERROR_COLORS = ('#c01c28', '#ff8078')
ORIGIN_COLORS = ('#f9e08b', '#705800') # this is a background


class HexView(Gtk.Box):
    """
    Table of the bytes of a memory region, with their addresses and as ASCII text.
    Only the visible rows are read. The scroll bar covers the whole region.

    read_memory: function that returns `length` bytes at `address`, or None
    write_memory: function that writes `data` to `address`
    """
    __gtype_name__ = 'HexView'
    __gsignals__ = {
        # address, when the user selects another cell
        'address-selected': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        # when the displayed memory was read again
        'refreshed': (GObject.SignalFlags.RUN_LAST, None, ()),
    }

    def __init__(self, read_memory, write_memory):
        super().__init__()
        self.read_memory = read_memory
        self.write_memory = write_memory
        self.editable = False
        self._display_type = 'byte'

        self.start = self.end = 0 # of the region, it is empty at first
        self.first_row = 0 # address of the first row of the region, may be before its start
        self.top = 0 # address of the first visible row
        self.cursor = 0
        self.anchor = 0 # the other end of the selection
        self.in_ascii = False # the part of the row that has the cursor
        self.origin = None # (address, length) of the highlighted value
        self.edit_text = '' # typed into the cell of the cursor, but not written yet
        self.pending = {} # address -> byte that was written, but not read back yet

        self._data = None # the memory from _data_start on, None if it cannot be read
        self._data_start = 0
        self._rows = MIN_ROWS
        self._address_width = 8 # in characters
        self._height = None
        self._refresh_id = None # of the pending refresh
        self._updating = False
        self._dragging = False
        self._scroll_delta = 0.0

        self.header = self._create_textview()
        self.body = self._create_textview()
        self.body.set_can_focus(True)
        self.body.connect('button-press-event', self._button_press_event_cb)
        self.body.connect('button-release-event', self._button_release_event_cb)
        self.body.connect('motion-notify-event', self._motion_notify_event_cb)
        self.body.connect('key-press-event', self._key_press_event_cb)
        self.body.connect('scroll-event', self._scroll_event_cb)
        self.body.connect('style-updated', self._style_updated_cb)

        # the text is never higher than its place, so it does not scroll by itself
        window = Gtk.ScrolledWindow()
        window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)
        window.add(self.body)
        window.connect('size-allocate', self._size_allocate_cb)
        self._window = window

        # a translation may have wide characters, so it is not a part of the header text
        address_label = Gtk.Label(label=_('Address'), halign=Gtk.Align.START, margin_start=MARGIN,
                                  ellipsize=Pango.EllipsizeMode.END, xalign=0)
        address_label.override_font(Pango.FontDescription(FONT))
        self._address_label = address_label
        header_overlay = Gtk.Overlay()
        header_overlay.add(self.header)
        header_overlay.add_overlay(address_label)

        table = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        table.pack_start(header_overlay, False, False, 0)
        table.pack_start(Gtk.Separator(), False, False, 0)
        table.pack_start(window, True, True, 0)
        # lines in the middle of both parts, like in Cheat Engine
        overlay = Gtk.Overlay()
        overlay.add(table)
        self._separators = []
        for i in range(2):
            separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.START)
            overlay.add_overlay(separator)
            overlay.set_overlay_pass_through(separator, True)
            self._separators.append(separator)

        self.adjustment = Gtk.Adjustment()
        self.adjustment.connect('value-changed', self._adjustment_changed_cb)
        self.pack_start(overlay, True, True, 0)
        self.pack_start(Gtk.Scrollbar.new(Gtk.Orientation.VERTICAL, self.adjustment), False, False, 0)

        self._style_updated_cb(self.body)
        self._measure_font()

    def _create_textview(self):
        textview = Gtk.TextView(editable=False, cursor_visible=False, can_focus=False,
                                left_margin=MARGIN, right_margin=MARGIN, wrap_mode=Gtk.WrapMode.NONE)
        textview.override_font(Pango.FontDescription(FONT))
        return textview

    # find out the size of a character, and make all fonts equally wide
    def _measure_font(self):
        font = Pango.FontDescription(FONT)
        layout = self.body.create_pango_layout('0' * 100)
        layout.set_font_description(font)
        natural_width = layout.get_size()[0] / 100
        self._row_height = layout.get_pixel_size()[1]
        dpi = self.get_screen().get_resolution()
        char_width = CHAR_WIDTH * font.get_size() * (dpi if dpi > 0 else 96) / 72
        self._char_width = char_width / Pango.SCALE # in pixels
        self._letter_spacing = round(char_width - natural_width)

    ###########################
    # what is shown

    @property
    def display_type(self):
        return self._display_type

    @display_type.setter
    def display_type(self, value):
        self._display_type = value
        self.edit_text = ''
        self._render()

    # show the region from `start` to `end`, then use go_to
    def set_region(self, start, end, editable):
        self.start = start
        self.end = end
        self.editable = editable
        self.edit_text = ''
        self.pending = {}
        self._address_width = max(8, len('%X' % (end,)))
        self._address_label.set_size_request(self._address_width * self._char_width, -1)
        self._address_label.set_max_width_chars(self._address_width)
        for separator, column in zip(self._separators, (self._address_width + 1 + HEX_WIDTH // 2,
                                                        self._address_width + 1 + HEX_WIDTH + BYTES_PER_ROW // 2)):
            # between two characters of the text, or in the middle of the space between two bytes
            x = MARGIN + column * self._char_width
            separator.set_margin_start(round(x - (self._char_width / 2 if separator is self._separators[0] else 0)))

    # highlight `length` bytes at `address`, and the address of their row
    def set_origin(self, address, length):
        self.origin = (address, length)
        self._render()

    # select the byte at `address` and show it in the first column, in the first row if possible
    def go_to(self, address):
        self.edit_text = ''
        self.pending = {}
        self.first_row = self.start - (self.start - address) % BYTES_PER_ROW
        self.cursor = self.anchor = address
        self.in_ascii = False
        self.top = address
        self._limit_top()
        self.refresh()

    # forget everything, e.g. because there is another process
    def clear(self):
        self.origin = None
        self.set_region(0, 0, False)
        self.go_to(0)

    # read the visible memory again
    def refresh(self):
        self._data_start = max(self.top, self.start)
        size = min(self.top + self._rows * BYTES_PER_ROW, self.end) - self._data_start
        self._data = self.read_memory(self._data_start, size) if size > 0 else None
        if self._data is not None:
            for address, value in list(self.pending.items()):
                offset = address - self._data_start
                if 0 <= offset < len(self._data) and self._data[offset] == value:
                    del self.pending[address]
        self._render()
        self.emit('refreshed')

    # return `length` bytes at `address`, or None
    def get_bytes(self, address, length):
        offset = address - self._data_start
        if self._data is not None and offset >= 0 and offset + length <= len(self._data):
            return self._data[offset:offset + length]
        if self.start <= address < self.end < address + length:
            return None # do not even try
        return self.read_memory(address, length)

    # Drop what was typed but not written, and what was written without success.
    # Return False if there was nothing.
    def cancel_edit(self):
        if not self.edit_text and not self.pending:
            return False
        self.edit_text = ''
        self.pending = {}
        self._render()
        return True

    def _get_total_rows(self):
        return -((self.first_row - self.end) // BYTES_PER_ROW)

    def _limit_top(self):
        last_top = self.first_row + (self._get_total_rows() - self._rows) * BYTES_PER_ROW
        self.top = max(self.first_row, min(self.top, last_top))

    def _scroll_to(self, top):
        old_top = self.top
        self.top = top
        self._limit_top()
        if self.top != old_top:
            self.refresh()

    # Return the byte at `address` as it is shown, or None if it cannot be read.
    def _get_shown_byte(self, address):
        if address in self.pending:
            return self.pending[address]
        offset = address - self._data_start
        if self._data is None or not 0 <= offset < len(self._data):
            return None
        return self._data[offset]

    # the first address of the cell with `address`
    def _get_cell(self, address):
        size = DISPLAY_TYPES[self._display_type][0]
        return address - (address - self.first_row) % size

    # the text of the cell at `address`, without what is typed there
    def _format_cell(self, address):
        size, width, format = DISPLAY_TYPES[self._display_type]
        if not self.start <= address <= self.end - size:
            return ' ' * width # it is not, or not completely, in this region
        data = [self._get_shown_byte(address + i) for i in range(size)]
        if None in data:
            return '??'.rjust(width)
        value = struct.unpack(format, bytes(data))[0]
        if format == 'B':
            return '%02X' % (value,)
        text = str(value)
        # prefer all digits, but do not cut off an exponent
        digits = width
        while len(text) > width:
            digits -= 1
            text = '%.*g' % (digits, value)
        return text.rjust(width)

    def _format_edited_cell(self):
        size, width, format = DISPLAY_TYPES[self._display_type]
        if format == 'B':
            return self.edit_text + self._format_cell(self.cursor)[1:]
        return (self.edit_text + '_')[-width:].rjust(width)

    def _render(self):
        size, width, format = DISPLAY_TYPES[self._display_type]
        edited_cell = self._get_cell(self.cursor) if self.edit_text else None
        lines = []
        rows = range(self.top, min(self.top + self._rows * BYTES_PER_ROW, self.end), BYTES_PER_ROW)
        for row in rows:
            cells = [self._format_edited_cell() if cell == edited_cell else self._format_cell(cell)
                     for cell in range(row, row + BYTES_PER_ROW, size)]
            text = ''
            for address in range(row, row + BYTES_PER_ROW):
                value = self._get_shown_byte(address)
                if not self.start <= address < self.end:
                    text += ' '
                elif value is None:
                    text += '?'
                else:
                    text += chr(value) if 0x20 <= value < 0x7f else '.'
            lines.append('%0*X %s %s' % (self._address_width, row, ' '.join(cells), text))

        header = ' ' * (self._address_width + 1)
        for i in range(0, BYTES_PER_ROW, size):
            header += ('%02X' % ((self.top + i) & 0xff,)).rjust(width) + ' '
        header += ''.join('%X' % ((self.top + i) & 0xf,) for i in range(BYTES_PER_ROW))

        self._set_text(self.header, header)
        self._set_text(self.body, '\n'.join(lines))
        self._highlight(rows)

        self._updating = True
        self.adjustment.configure((self.top - self.first_row) // BYTES_PER_ROW, 0,
                                  max(self._get_total_rows(), self._rows), 1, self._rows, self._rows)
        self._updating = False

    def _set_text(self, textview, text):
        buffer = textview.get_buffer()
        if buffer.get_property('text') != text:
            buffer.set_text(text)
        else:
            buffer.remove_all_tags(*buffer.get_bounds())
        buffer.apply_tag(self._get_tag(textview, 'font', letter_spacing=self._letter_spacing), *buffer.get_bounds())

    def _get_tag(self, textview, name, **properties):
        table = textview.get_buffer().get_tag_table()
        tag = table.lookup(name)
        if tag is None:
            tag = Gtk.TextTag(name=name, **properties)
            table.add(tag)
        return tag

    # apply the tag `name` to the visible bytes from `start` to `end`, which is excluded
    def _tag_bytes(self, name, start, end, in_hex=True, in_ascii=True):
        buffer = self.body.get_buffer()
        line_count = buffer.get_line_count()
        size, width, format = DISPLAY_TYPES[self._display_type]
        start = max(start, self.top)
        end = min(end, self.top + self._rows * BYTES_PER_ROW, self.end)
        while start < end:
            line = (start - self.top) // BYTES_PER_ROW
            if line >= line_count:
                break
            row = self.top + line * BYTES_PER_ROW
            last = min(end, row + BYTES_PER_ROW) - 1
            hex_column = self._address_width + 1
            ranges = []
            if in_hex:
                ranges.append((hex_column + (start - row) // size * (width + 1),
                               hex_column + (last - row) // size * (width + 1) + width))
            if in_ascii:
                ranges.append((hex_column + HEX_WIDTH + start - row, hex_column + HEX_WIDTH + last - row + 1))
            for first_column, end_column in ranges:
                buffer.apply_tag_by_name(name, buffer.get_iter_at_line_offset(line, first_column),
                                         buffer.get_iter_at_line_offset(line, end_column))
            start = last + 1

    def _highlight(self, rows):
        if not rows:
            return
        buffer = self.body.get_buffer()
        if self.origin is not None:
            address, length = self.origin
            self._tag_bytes('origin', address, address + length)
            if self.top <= address < self.top + len(rows) * BYTES_PER_ROW:
                line = (address - self.top) // BYTES_PER_ROW
                buffer.apply_tag_by_name('origin', buffer.get_iter_at_line_offset(line, 0),
                                         buffer.get_iter_at_line_offset(line, self._address_width))

        start, end = self.get_selection()
        # the same bytes are marked in the other part
        self._tag_bytes('selected', start, end, not self.in_ascii, self.in_ascii)
        self._tag_bytes('selected_other', start, end, self.in_ascii, not self.in_ascii)

        changed = [(address, address + 1) for address in self.pending]
        if self.edit_text:
            cell = self._get_cell(self.cursor)
            changed.append((cell, cell + DISPLAY_TYPES[self._display_type][0]))
        for first, last in changed:
            self._tag_bytes('pending', first, last)
            if start < last and first < end:
                # the error color may be unreadable on the color of the selection
                self._tag_bytes('pending_selected', max(first, start), min(last, end),
                                not self.in_ascii, self.in_ascii)

    ###########################
    # selection

    # return the first address, and the one after the last
    def get_selection(self):
        first, last = sorted((self.anchor, self.cursor))
        if self.in_ascii:
            return first, last + 1
        size = DISPLAY_TYPES[self._display_type][0]
        return max(self._get_cell(first), self.start), min(self._get_cell(last) + size, self.end)

    # move the cursor and write what was typed before
    def select(self, address, in_ascii=None, extend=False):
        if self.start >= self.end:
            return
        self._commit_edit(self.edit_text)
        self.edit_text = '' # it was invalid if it is still there
        self.cursor = max(self.start, min(address, self.end - 1))
        if not extend:
            self.anchor = self.cursor
        if in_ascii is not None:
            self.in_ascii = in_ascii

        # scroll if necessary
        row = self.cursor - (self.cursor - self.first_row) % BYTES_PER_ROW
        last_row = self.top + (self._rows - 1) * BYTES_PER_ROW
        if row < self.top:
            self._scroll_to(row)
        elif row > last_row:
            self._scroll_to(self.top + row - last_row)
        self._render()
        self.emit('address-selected', self.cursor)

    def _copy(self):
        start, end = self.get_selection()
        size, width, format = DISPLAY_TYPES[self._display_type]
        if end - start > MAX_COPY_SIZE:
            self.error_bell()
            return
        data = self.get_bytes(start, end - start)
        if data is None:
            self.error_bell()
            return
        if self.in_ascii:
            text = ''.join(chr(i) if 0x20 <= i < 0x7f else '.' for i in data)
        elif format == 'B':
            text = ' '.join('%02X' % (i,) for i in data)
        else:
            data = data[:len(data) // size * size]
            text = ' '.join(str(value) for value, in struct.iter_unpack(format, data))
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)

    ###########################
    # editing

    # handle a character that was typed
    def _type(self, char):
        size, width, format = DISPLAY_TYPES[self._display_type]
        if self.in_ascii:
            self._write(self.cursor, char.encode())
            self.select(self.cursor + 1)
        elif format == 'B':
            if char not in '0123456789abcdefABCDEF':
                return
            # write it as soon as it is complete
            self.edit_text += char.upper()
            if len(self.edit_text) < 2:
                self.anchor = self.cursor
                self._render()
            else:
                self.select(self.cursor + 1)
        else:
            self.anchor = self.cursor
            self.edit_text += char
            self._render()

    # write `text` to the cell of the cursor, return False if it is invalid
    def _commit_edit(self, text):
        if not text:
            return True
        size, width, format = DISPLAY_TYPES[self._display_type]
        cell = self._get_cell(self.cursor)
        if cell < self.start or cell + size > self.end:
            return False
        try:
            if format == 'B':
                if len(text) == 1: # the second digit stays
                    text += self._format_cell(cell)[1]
                data = bytes([int(text, 16)])
            elif format in 'fd':
                data = struct.pack(format, float(text))
            else:
                value = int(text, 16 if text.lower().startswith('0x') else 10)
                # unsigned numbers are fine as well
                data = struct.pack(format if value < 0 else format.upper(), value)
        except (ValueError, OverflowError, struct.error):
            return False
        self.edit_text = ''
        self._write(cell, data)
        return True

    # The bytes are in the error color until they have been read back.
    def _write(self, address, data):
        for i, value in enumerate(data):
            self.pending[address + i] = value
        self.write_memory(address, data)
        self.refresh()

    ###########################
    # callbacks

    def _style_updated_cb(self, body):
        is_dark = misc.has_dark_theme(body)
        context = body.get_style_context()
        found_bg, selected_bg = context.lookup_color('theme_selected_bg_color')
        found_fg, selected_fg = context.lookup_color('theme_selected_fg_color')
        if not found_bg or not found_fg:
            selected_bg = Gdk.RGBA(0.21, 0.52, 0.89, 1)
            selected_fg = Gdk.RGBA(1, 1, 1, 1)
        other_bg = selected_bg.copy()
        other_bg.alpha = 0.4

        # the later ones cover the earlier ones
        for name, properties in (('origin', {'background': ORIGIN_COLORS[is_dark]}),
                                 ('selected_other', {'background_rgba': other_bg}),
                                 ('selected', {'background_rgba': selected_bg, 'foreground_rgba': selected_fg}),
                                 ('pending', {'foreground': ERROR_COLORS[is_dark], 'weight': Pango.Weight.BOLD}),
                                 ('pending_selected', {'background': ERROR_COLORS[is_dark],
                                                       'foreground': 'black' if is_dark else 'white'})):
            tag = self._get_tag(body, name)
            for key, value in properties.items():
                tag.set_property(key.replace('_', '-'), value)

    def _size_allocate_cb(self, window, allocation):
        # changing the text now would be too early
        if allocation.height != self._height:
            self._height = allocation.height
            if self._refresh_id is None:
                self._refresh_id = GLib.idle_add(self._resize)

    def _resize(self):
        self._refresh_id = None
        rows = max(1, self._height // self._row_height)
        if rows != self._rows:
            self._rows = rows
            self._limit_top()
            self.refresh()
        return False # one-shot

    def _adjustment_changed_cb(self, adjustment):
        if not self._updating:
            self._scroll_to(self.first_row + round(adjustment.get_value()) * BYTES_PER_ROW)

    def _scroll_event_cb(self, body, event):
        rows, self._scroll_delta = misc.get_scroll_rows(event, self._scroll_delta)
        self._scroll_to(self.top + rows * BYTES_PER_ROW)
        return True

    # Return the address at a position, and whether it is in the part with the text.
    # The address column stands for the first byte of the row.
    def _get_address_at(self, x, y):
        size, width, format = DISPLAY_TYPES[self._display_type]
        row = max(0, min(int(y // self._row_height), self._rows - 1))
        column = int((x - MARGIN) // self._char_width) - self._address_width - 1
        in_ascii = column >= HEX_WIDTH
        if in_ascii:
            offset = column - HEX_WIDTH
        else:
            offset = max(column, 0) // (width + 1) * size
        return self.top + row * BYTES_PER_ROW + min(offset, BYTES_PER_ROW - 1), in_ascii

    def _button_press_event_cb(self, body, event):
        body.grab_focus()
        if event.button == Gdk.BUTTON_PRIMARY and event.type == Gdk.EventType.BUTTON_PRESS:
            self._dragging = True
            address, in_ascii = self._get_address_at(event.x, event.y)
            extend = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
            self.select(address, self.in_ascii if extend else in_ascii, extend)
        return True # the text itself cannot be selected

    def _button_release_event_cb(self, body, event):
        self._dragging = False
        return True

    def _motion_notify_event_cb(self, body, event):
        if self._dragging:
            address, in_ascii = self._get_address_at(event.x, event.y)
            # stay in the part where it started
            if in_ascii == self.in_ascii and address != self.cursor:
                self.select(address, extend=True)
        return False

    def _key_press_event_cb(self, body, event):
        if self.start >= self.end:
            return False
        modifiers = event.state & Gtk.accelerator_get_default_mod_mask()
        key = Gdk.keyval_name(event.keyval) or ''
        if key.startswith('KP_'):
            key = key[len('KP_'):]
        if modifiers == Gdk.ModifierType.CONTROL_MASK and key.lower() == 'c':
            self._copy()
            return True

        size = 1 if self.in_ascii else DISPLAY_TYPES[self._display_type][0]
        row = self.cursor - (self.cursor - self.first_row) % BYTES_PER_ROW
        page = max(1, self._rows - 1) * BYTES_PER_ROW
        is_control = bool(modifiers & Gdk.ModifierType.CONTROL_MASK)
        target = {'Left': self.cursor - size,
                  'Right': self.cursor + size,
                  'Up': self.cursor - BYTES_PER_ROW,
                  'Down': self.cursor + BYTES_PER_ROW,
                  'Page_Up': self.cursor - page,
                  'Page_Down': self.cursor + page,
                  'Home': self.start if is_control else row,
                  'End': self.end - 1 if is_control else row + BYTES_PER_ROW - 1}.get(key)
        if target is not None and not modifiers & Gdk.ModifierType.MOD1_MASK:
            if key in {'Up', 'Down'} and not self.start <= target < self.end:
                target = self.cursor
            self.select(target, extend=bool(modifiers & Gdk.ModifierType.SHIFT_MASK))
            return True

        if modifiers & ~Gdk.ModifierType.SHIFT_MASK:
            return False
        if key in {'Return', 'Enter'}:
            if not self._commit_edit(self.edit_text):
                self.error_bell() # it can still be corrected
            return True
        if key == 'BackSpace':
            self.edit_text = self.edit_text[:-1]
            self._render()
            return True
        char = chr(Gdk.keyval_to_unicode(event.keyval))
        if not ' ' <= char <= '~':
            return False
        if self.editable:
            self._type(char)
        else:
            self.error_bell()
        return True

GObject.type_register(HexView)
