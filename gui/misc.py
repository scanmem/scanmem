"""
    Misc functions for Game Conqueror
    
    Copyright (C) 2010,2011,2013 Wang Lu <coolwanglu(a)gmail.com>
    Copyright (C) 2013 Mattias <mattiasmun(a)gmail.com>
    Copyright (C) 2016 Andrea Stacchiotti <andreastacchiotti(a)gmail.com>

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

import bisect
import glob
import locale
import os
import re
import struct
import sys

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk
from gi.repository import Gdk
from gi.repository import GLib

# format a non-negative integer, e.g. 1234567 -> '1,234,567'
# `separator` and `grouping` are 'thousands_sep' and 'grouping' of locale.localeconv()
def group_digits(number, separator, grouping):
    digits = str(number)
    groups = []
    size = 0
    sizes = iter(grouping)
    while digits:
        # 0 repeats the previous size, CHAR_MAX ends the grouping
        new_size = next(sizes, 0)
        if new_size == locale.CHAR_MAX:
            break
        size = new_size or size
        if not size:
            break
        groups.insert(0, digits[-size:])
        digits = digits[:-size]
    if digits:
        groups.insert(0, digits)
    return separator.join(groups)

# check command syntax, data range etc.
# return a valid scanmem command
# raise if something is invalid
def check_scan_command (data_type, cmd, is_first_scan):
    if cmd == '':
        raise ValueError(_('No value provided'))
    if data_type == 'string':
        return '" ' + cmd

    cmd = cmd.strip()
    # hack for snapshot/update (TODO: make it possible with string)
    if cmd == '?':
        if is_first_scan:
            return 'snapshot'
        else:
            return 'update'

    if data_type == 'bytearray':
        bytes = cmd.split(' ')
        for byte in bytes:
            if byte.strip() == '':
                continue
            if len(byte) != 2:
                raise ValueError(_('Bad value: %s') % (byte, ))
            if byte == '??':
                continue
            try:
               _tmp = int(byte,16)
            except:
                raise ValueError(_('Bad value: %s') % (byte, ))
        return cmd
    else: # for numbers
        is_operator_cmd = cmd in {'=', '!=', '>', '<', '+', '-'}
        if not is_first_scan and is_operator_cmd:
            return cmd

        if is_first_scan and (is_operator_cmd or cmd[:2] in {'+ ', '- '}):
            raise ValueError(_('Command \"%s\" is not valid for the first scan') % (cmd[:2],))

        # evaluating the command
        range_nums = cmd.split("..")
        if len(range_nums) == 2:
            # range detected
            num_1 = eval_operand(range_nums[0])
            num_2 = eval_operand(range_nums[1])
            cmd = str(num_1) + ".." + str(num_2)
            check_int(data_type, num_1)
            check_int(data_type, num_2)
        else:
            # regular command processing
            if cmd[:2] in {'+ ', '- ', '> ', '< '}:
                num = cmd[2:]
                cmd = cmd[:2]
            elif cmd[:3] ==  '!= ':
                num = cmd[3:]
                cmd = cmd[:3]
            else:
                num = cmd
                cmd = ''
            num = eval_operand(num)
            cmd += str(num)
            check_int(data_type, num)

        # finally
        return cmd

# return the scanmem command for the values that were entered for a scan type
# `syntax` is the search syntax of the scan type, with %s in place of each value
# `value2` is only used by the scan type 'between'
# raise if something is invalid
def get_scan_command(scan_type, syntax, data_type, value, value2, is_first_scan):
    if scan_type == 'unknown':
        return 'snapshot'
    if scan_type == 'ignore':
        return 'update'
    if scan_type == 'between':
        if value.strip() == '' or value2.strip() == '':
            raise ValueError(_('No value provided'))
        # scanmem needs the smaller number first
        syntax = syntax % tuple(sorted((eval_operand(value.strip()), eval_operand(value2.strip()))))
    elif '%s' in syntax:
        # without a value some operators have another meaning
        if value.strip() == '' and scan_type != 'exact':
            raise ValueError(_('No value provided'))
        syntax = syntax % (value,)
    return check_scan_command(data_type, syntax, is_first_scan)

# evaluate the expression
def eval_operand(s):
    try:
        v = eval(s)
        if isinstance(v, (int, float)):
            return v
    except:
        pass

    raise ValueError(_('Bad value: %s') % (s,))

# return the number of a hexadecimal `text` with or without 0x
# raise if it is invalid
def parse_hex(text):
    text = text.strip()
    if not re.fullmatch('(0x)?[0-9a-f]+', text, re.IGNORECASE):
        raise ValueError(_('Bad value: %s') % (text,))
    return int(text, 16)

# return the number of a hexadecimal address with or without 0x
# raise if it is invalid or above `max_address`
def parse_address(text, max_address):
    addr = parse_hex(text)
    if addr > max_address:
        raise ValueError(_('Bad value: %s') % (text.strip(),))
    return addr

# return the last of `regions` that shares memory with `region`, or None
# All regions are tuples that start with the address and the size. The list has to
# be in ascending order and without overlaps.
def find_overlapping_region(regions, region):
    start, size = region[:2]
    i = bisect.bisect_left(regions, (start + size,))
    if i > 0 and regions[i - 1][0] + regions[i - 1][1] > start:
        return regions[i - 1]
    return None

# check if a number is a valid integer
# raise an exception if not
def check_int (data_type, num):
    if data_type.startswith('int'):
        if not isinstance(num, int):
            raise ValueError(_('%s is not an integer') % (num,))
        if data_type == 'int':
            width = 64
        else:
            width = int(data_type[len('int'):])
        if num > ((1<<width)-1) or num < -(1<<(width-1)):
            raise ValueError(_('%s is too bulky for %s') % (num, data_type))
    return

# convert [a,b,c] into a liststore that [[a],[b],[c]], where a,b,c are strings
def build_simple_str_liststore(l):
    r = Gtk.ListStore(str)
    for e in l:
        r.append([e])
    return r

# set active item of the `combobox`
# such that the value at `col` is `name`
def combobox_set_active_item(combobox, name, col=0):
    model = combobox.get_model()
    iter = model.get_iter_first()
    while iter is not None:
        if model.get_value(iter, col) == name:
            break
        iter = model.iter_next(iter)
    if iter is None:
        raise ValueError(_('Cannot locate item: %s')%(name,))
    combobox.set_active_iter(iter)

# indent the options of the Gtk.ComboBoxText `combobox`
# `levels` has the indentation level of each option text
def combobox_indent_options(combobox, levels):
    drawing_button = False

    def data_func(layout, cell, model, iter, data=None):
        text = model.get_value(iter, 0)
        indent = '' if drawing_button else '\u2003' * levels[text] # em spaces
        cell.set_property('text', indent + text)
    combobox.set_cell_data_func(combobox.get_cells()[0], data_func)

    # the button of the combobox shows the active option with the same renderer,
    # but the indentation makes no sense there
    try:
        gi.require_foreign('cairo')
    except ImportError:
        return # 'draw' handlers do not work without pycairo, so leave it indented
    def set_drawing_button(cell_view, cr, value):
        nonlocal drawing_button
        drawing_button = value
        return False
    combobox.get_child().connect('draw', set_drawing_button, True)
    combobox.get_child().connect_after('draw', set_drawing_button, False)

# open the options of `combobox` when a click ends, instead of when it starts
# GTK opens them on the button press, and may then close them on the release,
# which under XWayland happens on every click
def combobox_open_on_click(combobox):
    def event_cb(button, event):
        if event.type not in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.BUTTON_RELEASE):
            return False
        if event.button.button != Gdk.BUTTON_PRIMARY:
            return False
        if event.type == Gdk.EventType.BUTTON_RELEASE:
            # like any button, do nothing if the pointer was moved away
            inside = (0 <= event.button.x < button.get_allocated_width() and
                      0 <= event.button.y < button.get_allocated_height())
            if inside:
                combobox.popup()
        return True

    # the button is nested in internal children, which get_children() does not list
    def connect_button(child):
        if isinstance(child, Gtk.ToggleButton):
            child.connect('event', event_cb)
        elif isinstance(child, Gtk.Container):
            child.forall(connect_button)
    combobox.forall(connect_button)

    # a single column grid opens below the combobox. Without it GTK puts the
    # active option over the combobox, and near the top of the screen that leaves
    # the menu scrolled, with arrows over the first and last options
    combobox.set_wrap_width(1)

# check if the theme gives `widget` light text, which means a dark background
def has_dark_theme(widget):
    text = widget.get_style_context().get_color(Gtk.StateFlags.NORMAL)
    return 0.299 * text.red + 0.587 * text.green + 0.114 * text.blue > 0.5

# return by how many rows the scroll event `event` moves a view, and the rest of a row
# that it did not move yet. Pass this as `rest` for the next event, at first it is 0
def get_scroll_rows(event, rest, rows_per_step=3):
    if event.state & Gtk.accelerator_get_default_mod_mask():
        return 0, rest
    is_smooth, delta_x, delta_y = event.get_scroll_deltas()
    if not is_smooth:
        delta_y = {Gdk.ScrollDirection.UP: -1, Gdk.ScrollDirection.DOWN: 1}.get(event.direction, 0)
    rest += delta_y * rows_per_step
    rows = int(rest)
    return rows, rest - rows

# set the theme of the application, `theme` is 'system', 'dark' or 'light'
def set_theme(theme):
    settings = Gtk.Settings.get_default()
    # go back to the theme of the desktop, the others are derived from it
    for name in ('gtk-theme-name', 'gtk-application-prefer-dark-theme', 'gtk-icon-theme-name'):
        settings.reset_property(name)
    if theme == 'system':
        return
    dark = (theme == 'dark')

    # A theme may have its dark variant inside, or as a separate theme with a
    # suffix, or not at all. The CSS of the user can also set fixed colors. So
    # look at the result, and use the default theme of GTK if nothing else fits.
    system_name = settings.props.gtk_theme_name
    candidates = [system_name] + _get_theme_variants(system_name, dark)
    settings.props.gtk_application_prefer_dark_theme = dark
    for name in [n for n in candidates if _is_gtk_theme_installed(n)] + ['Adwaita']:
        settings.props.gtk_theme_name = name
        window = Gtk.Window() # existing widgets may not be up to date yet
        is_dark = has_dark_theme(window)
        window.destroy()
        if is_dark == dark:
            break

    # many icons have a fixed color, which must fit the background
    for name in _get_theme_variants(settings.props.gtk_icon_theme_name, dark):
        if _is_icon_theme_installed(name):
            settings.props.gtk_icon_theme_name = name
            break

# possible names of the dark or light variant of a theme, e.g. Breeze and Breeze-Dark
def _get_theme_variants(name, dark):
    base = re.sub('[-_](dark|light)$', '', name, flags=re.IGNORECASE)
    suffixes = ('-dark', '-Dark') if dark else ('-light', '-Light')
    return [base + suffix for suffix in suffixes] + [base]

# GTK silently uses its default theme instead of a missing one
def _is_gtk_theme_installed(name):
    dirs = [os.path.join(GLib.get_home_dir(), '.themes')]
    dirs += [os.path.join(d, 'themes') for d in [GLib.get_user_data_dir()] + GLib.get_system_data_dirs()]
    return any(glob.glob(os.path.join(glob.escape(os.path.join(d, name)), 'gtk-3.*', 'gtk.css'))
               for d in dirs)

def _is_icon_theme_installed(name):
    return any(os.path.isfile(os.path.join(d, name, 'index.theme'))
               for d in Gtk.IconTheme.get_default().get_search_path())

# values that could not be read have no number, they come first
def _sort_number(string):
    try:
        return float(string)
    except ValueError:
        return float('-inf')

# sort column according to datatype (callback for TreeView)
def value_compare(treemodel, iter1, iter2, user_data):
    sort_col, isnumeric = user_data

    string1 = treemodel.get_value(iter1, sort_col)
    string2 = treemodel.get_value(iter2, sort_col)

    if (isnumeric):
        val1 = _sort_number(string1)
        val2 = _sort_number(string2)
    else:
        val1 = string1
        val2 = string2

    if val1 >  val2: return 1
    if val1 == val2: return 0
    return -1

# format number in base16 (callback for TreeView)
def format16(col, cell, model, iter, hex_col):
    cell.set_property("text", "%x" % model.get_value(iter, hex_col))

# append a column to `treeview`, with given `title`
# keyword parameters
#   data_func -- if not None, called to set up the renderer of each row
#   renderer_class -- default: Gtk.CellRendererText
#   attributes --  if not None, will be applied to renderer
#   properties -- if not None, will be applied to renderer
#   signals -- if not None, will be connected to renderer
# the latter two should be a list of tuples, i.e.  ((name1, value1), (name2, value2))
# return the new column
def treeview_append_column(treeview, title, sort_id=None, resizable=True, hex_col=None, data_func=None, **kwargs):
    renderer_class = kwargs.get('renderer_class', Gtk.CellRendererText)
    attributes = kwargs.get('attributes')
    properties = kwargs.get('properties')
    signals = kwargs.get('signals')

    column = Gtk.TreeViewColumn(title)
    treeview.append_column(column)
    if sort_id is not None:
        column.set_sort_column_id(sort_id)
    column.set_resizable(resizable)
    renderer = renderer_class()
    column.pack_start(renderer, True)
    if hex_col is not None:
        column.set_cell_data_func(renderer, format16, hex_col)
    elif data_func is not None:
        column.set_cell_data_func(renderer, data_func)
    if attributes:
        for k,v in attributes:
            column.add_attribute(renderer, k, v)
    if properties:
        for k,v in properties:
            renderer.set_property(k,v)
    if signals:
        for k,v in signals:
            renderer.connect(k,v)
    return column

# data is optional data to callback
def menu_append_item(menu, name, callback, data=None):
    item = Gtk.MenuItem(label=name)
    menu.append(item)
    item.connect('activate', callback, data)

# Call `decode` on external raw data and `encode` to work with the
# memory representation
def decode(raw_bytes, errors='strict'):
    return raw_bytes.decode(errors=errors)

def encode(unicode_string, errors='strict'):
    return unicode_string.encode(errors=errors)

# Convert codepoints to integers byte by byte
def str2bytes(string):
    return bytes(string)

# check if the raw bytes `data` of a match are what scanmem listed as `listed`
# scanmem rounds floats, lists most integers as unsigned, and replaces the
# unprintable characters of strings, so the text can differ from our own
def is_listed_value(typename, data, listed):
    if typename == 'bytearray':
        return listed.split() == ['%02x' % (i,) for i in data]
    if typename == 'string':
        return listed == ''.join(chr(i) if 0x20 <= i < 0x7f else '.' for i in data)
    if typename.startswith('float'):
        value = struct.unpack('f' if typename == 'float32' else 'd', data)[0]
        return listed.replace('-nan', 'nan') == '%g' % (value,)
    # integers
    return int(listed) in (int.from_bytes(data, sys.byteorder, signed=False),
                           int.from_bytes(data, sys.byteorder, signed=True))
