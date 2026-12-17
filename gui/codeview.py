"""
    CodeView: table with the machine instructions of a memory region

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

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk
from gi.repository import Gdk
from gi.repository import GLib
from gi.repository import GObject
from gi.repository import Pango

import disasm
import misc

# text colors of the operands, (on a light background, on a dark one)
COLORS = {'register': ('#a51d2d', '#ff8078'),
          'number': ('#1a5fb4', '#78aeed'),
          'symbol': ('#1b7a43', '#57e389')}
MNEMONIC_WIDTH = 7 # in characters
ADDRESS_COLUMN_WIDTH = 190 # in pixels
DEFAULT_ROWS = 10 # before the size is known


class CodeView(Gtk.Box):
    """
    Only the visible rows are in the table. The scroll bar covers the whole region.

    read_memory: function that returns `length` bytes at `address`, or None
    """
    __gtype_name__ = 'CodeView'
    __gsignals__ = {
        # address, when the user selects a row
        'address-selected': (GObject.SignalFlags.RUN_LAST, None, (object,)),
    }

    def __init__(self, read_memory):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.read_memory = read_memory
        self.disassembler = disasm.Disassembler()
        self.modules = None
        self.region = None # (start, end)
        self.top = 0
        self.selected = None # address
        self.instructions = []
        self._updating = False
        self.is_dark = None
        self._refresh_id = None # of the pending refresh
        self._height = None
        self._scroll_delta = 0.0

        self.title = Gtk.Label(ellipsize=Pango.EllipsizeMode.MIDDLE, selectable=True, can_focus=False)
        # contents:                  address text, bytes, markup, plain text, comment
        self.store = Gtk.ListStore(str, str, str, str, str)
        self.treeview = Gtk.TreeView(model=self.store, enable_search=False)
        self.treeview.set_size_request(-1, 60)
        for title, data_func, attributes in ((_('Address'), None, (('text', 0),)),
                                             (_('Bytes'), None, (('text', 1),)),
                                             (_('Opcode'), self._opcode_data_func, None),
                                             (_('Comment'), None, (('text', 4),))):
            properties = [('family', 'monospace')]
            if title == _('Address'):
                properties.append(('ellipsize', Pango.EllipsizeMode.MIDDLE)) # the end is the offset
            column = misc.treeview_append_column(self.treeview, title, data_func=data_func,
                                                 attributes=attributes, properties=properties)
            if title == _('Address'):
                column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
                column.set_fixed_width(ADDRESS_COLUMN_WIDTH)
        self.treeview.get_selection().connect('changed', self._selection_changed_cb)
        self.treeview.connect('key-press-event', self._key_press_event_cb)
        self.treeview.connect('scroll-event', self._scroll_event_cb)
        self.treeview.connect('size-allocate', self._size_allocate_cb)
        self.treeview.connect('style-updated', self._style_updated_cb)
        self._style_updated_cb(self.treeview)

        # the table is never higher than its place, so it does not scroll by itself
        window = Gtk.ScrolledWindow()
        window.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.EXTERNAL)
        window.add(self.treeview)
        self.adjustment = Gtk.Adjustment()
        self.adjustment.connect('value-changed', self._adjustment_changed_cb)
        box = Gtk.Box()
        box.pack_start(window, True, True, 0)
        box.pack_start(Gtk.Scrollbar.new(Gtk.Orientation.VERTICAL, self.adjustment), False, False, 0)

        self.pack_start(self.title, False, False, 2)
        if not self.disassembler.is_available():
            hint = Gtk.Label(label=_('Install the library capstone (version 4 or 5) to see the opcodes.'),
                             wrap=True)
            self.pack_start(hint, True, True, 5)
            return
        self.pack_start(box, True, True, 0)

    # show the code at `address`, which is in the region from `start` to `end`
    def show_address(self, modules, start, end, address):
        self.modules = modules
        self.region = (start, end)
        self.top = self.selected = address
        self.refresh()

    def clear(self):
        self.modules = self.region = self.selected = None
        self.instructions = []
        self.store.clear()
        self.title.set_text('')

    # read the visible rows again
    def refresh(self):
        if self.region is None or not self.disassembler.is_available():
            return
        rows = self._get_row_count()
        arch = self.modules.get_arch(self.top)
        # one more, since the last one may be cut off
        size = min(self.disassembler.get_max_size(arch, rows + 1), self.region[1] - self.top)
        data = self.read_memory(self.top, size)
        self.instructions = self.disassembler.disassemble(arch, data, self.top, rows) if data else []

        contents = [self._format_row(instruction) for instruction in self.instructions]
        if not contents:
            contents = [(self.modules.format(self.top), '??', '??', '??', '')]
        self._updating = True
        # only touch what is different, to not disturb the user
        for i, row in enumerate(contents):
            if i >= len(self.store):
                self.store.append(row)
            elif tuple(self.store[i]) != row:
                self.store[i] = row
        while len(self.store) > len(contents):
            self.store.remove(self.store.get_iter(len(self.store) - 1))

        selection = self.treeview.get_selection()
        selected = self._find_row(self.selected)
        if selected is None:
            selection.unselect_all()
        elif not selection.path_is_selected(Gtk.TreePath(selected)):
            self.treeview.set_cursor(selected)
        visible_size = sum(len(i.data) for i in self.instructions) or 1
        self.adjustment.configure(self.top - self.region[0], 0, self.region[1] - self.region[0],
                                  1, visible_size, visible_size)
        self._updating = False
        self.title.set_text(self.modules.format(self.selected))

    def scroll(self, rows):
        if self.region is None or rows == 0:
            return
        if rows > 0:
            # the last instruction stays visible
            following = self.instructions[min(rows, len(self.instructions) - 1):]
            top = following[0].address if following else self.top
        else:
            arch = self.modules.get_arch(self.top)
            # a longer way makes it more likely to find the right start
            size = min(self.disassembler.get_max_size(arch, 1 - rows), self.top - self.region[0])
            data = self.read_memory(self.top - size, size) if size else None
            found = self.disassembler.disassemble_before(arch, data, self.top, -rows) if data else []
            top = found[0].address if found else self.top
        self._set_top(top)

    def _set_top(self, top):
        if top != self.top:
            self.top = top
            self.refresh()

    def _find_row(self, address):
        for i, instruction in enumerate(self.instructions):
            if instruction.address == address:
                return i
        return None

    def _get_row_count(self):
        if not len(self.store) or not self.treeview.get_realized():
            return DEFAULT_ROWS
        row_height = self.treeview.get_background_area(Gtk.TreePath(0), self.treeview.get_column(0)).height
        if row_height <= 0:
            return DEFAULT_ROWS
        return max(1, self.treeview.get_visible_rect().height // row_height)

    def _format_row(self, instruction):
        tokens, comment = disasm.annotate(instruction, self.modules)
        mnemonic = instruction.mnemonic.ljust(MNEMONIC_WIDTH) + ' '
        markup = '<b>%s</b>' % (GLib.markup_escape_text(mnemonic),)
        for text, kind in tokens:
            text = GLib.markup_escape_text(text)
            if kind is not None:
                text = '<span foreground="%s">%s</span>' % (COLORS[kind][self.is_dark], text)
            markup += text
        return (self.modules.format(instruction.address),
                ' '.join('%02X' % (i,) for i in instruction.data),
                markup, mnemonic + ''.join(text for text, kind in tokens), comment)

    # callbacks

    def _opcode_data_func(self, column, cell, model, iter, data=None):
        # selected rows keep the text color that fits their background
        if self.treeview.get_selection().iter_is_selected(iter):
            cell.set_property('text', model.get_value(iter, 3))
            cell.set_property('attributes', None)
        else:
            cell.set_property('markup', model.get_value(iter, 2))

    def _style_updated_cb(self, treeview):
        # other changes are not relevant, e.g. every scan disables the window for a while
        is_dark = misc.has_dark_theme(treeview)
        if is_dark != self.is_dark:
            self.is_dark = is_dark
            # this can be called at any time, e.g. while GTK draws
            self._queue_refresh()

    def _size_allocate_cb(self, treeview, allocation):
        if allocation.height != self._height:
            self._height = allocation.height
            self._queue_refresh()

    def _queue_refresh(self):
        if self._refresh_id is None:
            self._refresh_id = GLib.idle_add(self._queued_refresh)

    def _queued_refresh(self):
        self._refresh_id = None
        self.refresh()
        return False # one-shot

    def _selection_changed_cb(self, selection):
        if self._updating:
            return
        model, iter = selection.get_selected()
        if iter is None:
            return
        row = model.get_path(iter)[0]
        if row < len(self.instructions):
            self.selected = self.instructions[row].address
            self.title.set_text(self.modules.format(self.selected))
            self.emit('address-selected', self.selected)

    def _adjustment_changed_cb(self, adjustment):
        if self._updating or self.region is None:
            return
        top = self.region[0] + int(adjustment.get_value())
        arch = self.modules.get_arch(top)
        if arch in (disasm.ARM, disasm.ARM64):
            top -= top % disasm.ARM_INSTRUCTION_SIZE
        else:
            # go back to the start if this is in the middle of an instruction
            size = min(self.disassembler.get_max_size(arch, 4), top - self.region[0])
            data = self.read_memory(top - size, size) if size else None
            found = self.disassembler.disassemble(arch, data, top - size) if data else []
            while found and found[-1].mnemonic == 'db':
                top = found.pop().address
        if adjustment.get_value() + self.region[0] > self.top >= top:
            self.scroll(1) # do not get stuck at a long instruction
        else:
            self.top = top
        # the position may have been corrected
        self.refresh()

    def _scroll_event_cb(self, treeview, event):
        rows, self._scroll_delta = misc.get_scroll_rows(event, self._scroll_delta)
        self.scroll(rows)
        return True

    def _key_press_event_cb(self, treeview, event):
        if self.region is None or event.state & Gtk.accelerator_get_default_mod_mask():
            return False
        key = Gdk.keyval_name(event.keyval)
        if key in {'Up', 'KP_Up', 'Down', 'KP_Down'}:
            direction = -1 if key.endswith('Up') else 1
            row = self._find_row(self.selected)
            if row is None:
                row = 0
            elif 0 <= row + direction < len(self.instructions):
                row += direction
            else:
                self.scroll(direction)
                row = 0 if direction < 0 else len(self.instructions) - 1
            if self.instructions:
                self.treeview.set_cursor(row)
        elif key in {'Page_Up', 'KP_Page_Up'}:
            self.scroll(-max(1, len(self.instructions) - 1))
        elif key in {'Page_Down', 'KP_Page_Down'}:
            self.scroll(len(self.instructions) - 1)
        elif key in {'Home', 'KP_Home'}:
            self._set_top(self.region[0])
        elif key in {'End', 'KP_End'}:
            self.adjustment.set_value(self.adjustment.get_upper() - self.adjustment.get_page_size())
        else:
            return False
        return True

GObject.type_register(CodeView)
