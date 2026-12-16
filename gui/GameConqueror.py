#!/usr/bin/env python3
"""
    Game Conqueror: a graphical game cheating tool, using scanmem as its backend
    
    Copyright (C) 2009-2011,2013 Wang Lu <coolwanglu(a)gmail.com>
    Copyright (C) 2010 Bryan Cain
    Copyright (C) 2013 Mattias Muenster <mattiasmun(a)gmail.com>
    Copyright (C) 2014-2018 Sebastian Parschauer <s.parschauer(a)gmx.de>
    Copyright (C) 2016-2017 Andrea Stacchiotti <andreastacchiotti(a)gmail.com>
    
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


import sys
import os
import argparse
import struct
import platform
import threading
import json
import re

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk
from gi.repository import Gdk
from gi.repository import GdkPixbuf
from gi.repository import GObject
from gi.repository import GLib
from gi.repository import Pango

from consts import *
from hexview import HexView
from codeview import CodeView
from scanmem import Scanmem
import disasm
import misc
import processlist

import locale
import gettext

# SETTINGS has the defaults, this file has what was changed in the settings dialog
SETTINGS_FILE = os.path.join(GLib.get_user_config_dir(), 'gameconqueror', 'settings.json')
THEMES = ['system', 'dark', 'light']
# the languages in po/LINGUAS and English, each with its own name for itself
LANGUAGES = {'sr_ME': 'Crnogorski',
             'de': 'Deutsch',
             'en': 'English',
             'es': 'Español',
             'it': 'Italiano',
             'ru': 'Русский',
             'uk': 'Українська',
             'ka': 'ქართული',
             'ja': '日本語'}
# columns of the scan results that can be hidden, unlike the address and the value
RESULT_COLUMNS = ['offset', 'region_type', 'previous']

def load_settings():
    try:
        with open(SETTINGS_FILE, 'r') as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return # not saved yet, or damaged
    if not isinstance(saved, dict):
        return
    for name, choices in (('theme', THEMES), ('language', ['system'] + list(LANGUAGES))):
        if saved.get(name) in choices:
            SETTINGS[name] = saved[name]
    columns = saved.get('result_columns')
    if isinstance(columns, list):
        # without unknown and repeated ones
        SETTINGS['result_columns'] = [name for i, name in enumerate(columns)
                                      if name in RESULT_COLUMNS and name not in columns[:i]]
    if isinstance(saved.get('cheatlist_value_hex'), bool):
        SETTINGS['cheatlist_value_hex'] = saved['cheatlist_value_hex']

# This must be done before any text is translated
def set_language(language):
    if language == 'system':
        return
    os.environ['LANGUAGE'] = language
    # LANGUAGE is ignored in the C locale, any other one will do
    if locale.setlocale(locale.LC_MESSAGES).split('.')[0] in ('C', 'POSIX'):
        for name in ('en_US.UTF-8', locale.normalize(language + '.UTF-8')):
            try:
                locale.setlocale(locale.LC_MESSAGES, name)
                break
            except locale.Error:
                pass # not installed

load_settings()
set_language(SETTINGS['language'])

# Keep the digit grouping of the user's locale, the next line resets it
try:
    locale.setlocale(locale.LC_NUMERIC, '')
except locale.Error:
    pass # not installed
NUMBER_FORMAT = locale.localeconv()

# In some locale, ',' is used in float numbers
locale.setlocale(locale.LC_NUMERIC, 'C')
locale.bindtextdomain(GETTEXT_PACKAGE, LOCALEDIR);
gettext.install(GETTEXT_PACKAGE, LOCALEDIR, names=('_'));

CLIPBOARD = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
WORK_DIR = os.path.dirname(sys.argv[0])
PROGRESS_INTERVAL = 100 # for scan progress updates
DATA_WORKER_INTERVAL = 500 # for read(update)/write(lock)
PROCESS_LIST_INTERVAL = 500 # for updates of the process list while it is open
SCAN_RESULT_LIST_LIMIT = 10000 # maximal number of entries that can be displayed
FONT_SIZE = 9 # in points, the font family is the one of the desktop
PROGRESSBAR_HEIGHT = 14 # in pixels
NEWTAB_BUTTON_SIZE = 24 # in pixels, both width and height, without the border
LOGO_SIZE = 36 # in pixels, the height of the row with the process label and the progress bar
PROCESS_ICON_SIZE = 24 # in pixels, both width and height
TOOLTIP_MAX_CHARS = 500 # some command lines would fill the screen
TAB_NAME_MAX_CHARS = 20 # longer tab names are ellipsized
# text color of scan results whose value changed since the last scan
CHANGED_COLOR_ON_LIGHT = '#c01c28'
CHANGED_COLOR_ON_DARK = '#ff8078' # plain red is hard to read on a dark background

# text color of memory regions that could not be read
WARNING_COLOR_ON_LIGHT = '#9c4a00'
WARNING_COLOR_ON_DARK = '#ffb454'

# in the order of the selector, each with its indentation level there
SCAN_VALUE_TYPES = {'number': 0,
                    'int': 1, 'int8': 2, 'int16': 2, 'int32': 2, 'int64': 2,
                    'float': 1, 'float32': 2, 'float64': 2,
                    'bytearray': 0,
                    'string': 0}

# other names of the scan value types, and what they are, for the help window
# %s is the range of the values
SCAN_VALUE_TYPES_HELP = {
    'number':    (_('all'), _('Any number. Searches for all types of int and float')),
    'int':       (_('integer'), _('Whole number of any size. Searches for int8, int16, int32 and int64')),
    'int8':      (_('byte, char'), _('Whole number in 1 byte, %s')),
    'int16':     (_('2 bytes, short, word'), _('Whole number in 2 bytes, %s')),
    'int32':     (_('4 bytes, int, dword'), _('Whole number in 4 bytes, %s. The most common one')),
    'int64':     (_('8 bytes, long long, qword'), _('Whole number in 8 bytes, %s')),
    'float':     (_('floating point, decimal'), _('Decimal number of any size. Searches for float32 and float64')),
    'float32':   (_('float, single'), _('Decimal number in 4 bytes, with about 7 digits. The most common one')),
    'float64':   (_('double'), _('Decimal number in 8 bytes, with about 15 digits')),
    'bytearray': (_('array of bytes, AOB'), _('Sequence of bytes in hexadecimal notation, e.g. FE DC ?? 98')),
    'string':    (_('text'), _('Text in UTF-8 or ASCII. Upper and lower case are different'))}

# names of the scan types, and the search syntax they stand for
# each %s is a value input that is needed
SCAN_TYPES = {'exact':        (_('Exact Value'), '%s'), # can also be any other search syntax
              'bigger':       (_('Bigger than...'), '> %s'),
              'smaller':      (_('Smaller than...'), '< %s'),
              'between':      (_('Value between...'), '%s..%s'),
              'unknown':      (_('Unknown initial value'), '?'),
              'increased':    (_('Increased value'), '+'),
              'increased_by': (_('Increased value by ...'), '+ %s'),
              'decreased':    (_('Decreased value'), '-'),
              'decreased_by': (_('Decreased value by ...'), '- %s'),
              'changed':      (_('Changed value'), '!='),
              'unchanged':    (_('Unchanged value'), '='),
              'ignore':       (_('Ignore value'), '?')}
FIRST_SCAN_TYPES = ['exact', 'bigger', 'smaller', 'between', 'unknown']
NEXT_SCAN_TYPES = ['exact', 'bigger', 'smaller', 'between',
                   'increased', 'increased_by', 'decreased', 'decreased_by',
                   'changed', 'unchanged', 'ignore']
# scanmem cannot compare bytearrays and strings in any other way
NON_NUMERIC_SCAN_TYPES = {'exact', 'unknown', 'ignore'}

LOCK_FLAG_TYPES = misc.build_simple_str_liststore(['=', '+', '-'])

MEMORY_TYPES = ['int8', 'uint8',
                'int16', 'uint16',
                'int32', 'uint32',
                'int64', 'uint64',
                'float32', 'float64',
                'bytearray', 'string']

SEARCH_SCOPE_NAMES = [_('Basic'), _('Normal'), _('Writable'), _('Full')]

# the memory regions that each scope scans; sm_readmaps() in maps.c selects them
SEARCH_SCOPE_DESCRIPTIONS = [
    _('Scans the writable memory of the heap, stack, and executable'),
    _('Scans the same memory as Basic plus writable memory without a file'),
    _('Scans all writable memory including that of shared libraries'),
    _('Scans all readable memory including code and read-only data')]

# the range of addresses that is scanned by default
# 64-bit programs on x86-64 only use the lower half of the 48-bit address space
MAX_ADDRESS = 2 ** (8 * struct.calcsize('P')) - 1
DEFAULT_SCAN_RANGE = (0, 0x7fffffffffff if platform.machine() == 'x86_64' and MAX_ADDRESS > 2 ** 32
                         else MAX_ADDRESS)

# convert type names used by scanmem into ours
TYPENAMES_S2G = {'I64':'int64'
                ,'I64s':'int64'
                ,'I64u':'uint64'
                ,'I32':'int32'
                ,'I32s':'int32'
                ,'I32u':'uint32'
                ,'I16':'int16'
                ,'I16s':'int16'
                ,'I16u':'uint16'
                ,'I8':'int8'
                ,'I8s':'int8'
                ,'I8u':'uint8'
                ,'F32':'float32'
                ,'F64':'float64'
                ,'bytearray':'bytearray'
                ,'string':'string'
                }   

# convert our typenames into struct format characters
TYPENAMES_G2STRUCT = {'int8':'b'
                     ,'uint8':'B'
                     ,'int16':'h'
                     ,'uint16':'H'
                     ,'int32':'i'
                     ,'uint32':'I'
                     ,'int64':'q'
                     ,'uint64':'Q'
                     ,'float32':'f'
                     ,'float64':'d'
                     }
        
# sizes in bytes of integer and float types
TYPESIZES = {'int8':1
            ,'uint8':1
            ,'int16':2
            ,'uint16':2
            ,'int32':4
            ,'uint32':4
            ,'int64':8
            ,'uint64':8
            ,'float32':4
            ,'float64':8
            }

class ScanTab():
    """
    The state of one scan tab. The scan widgets are shared by all tabs, so the
    inputs of the current tab are only up to date here after switching away.
    """
    def __init__(self, name, session, data_type, search_scope, scan_range):
        self.name = name
        self.session = session # of the backend
        self.is_first_scan = True
        self.search_text = ''
        self.search_text2 = '' # only used by the scan type 'between'
        self.scan_type = 'exact'
        self.data_type = data_type
        self.search_scope = search_scope
        self.scan_range = scan_range # the texts of both inputs
        # liststore contents:           addr,                value, type, valid, offset,              region type, match_id,
        self.liststore = Gtk.ListStore(GObject.TYPE_UINT64, str,   str,  bool,  GObject.TYPE_UINT64, str,         int,
        #                              value as listed by the last scan, unchanged live value (None if not seen yet), changed
                                       str,                              str,                                         bool,
        #                              value during the last scan, formatted like the live value, empty if not shown
                                       str)
        self.has_previous_values = False # was that column filled?

        self.page = Gtk.Box() # always empty, the notebook is only used for its tabs
        self.page.show()
        self.label = None
        self.close_button = None
        self.rename_on_release = False # set by a double click


class GameConqueror():
    def __init__(self):
        ##################################
        # init GUI
        gtk_settings = Gtk.Settings.get_default()
        font = Pango.FontDescription(gtk_settings.props.gtk_font_name)
        font.set_size(FONT_SIZE * Pango.SCALE)
        gtk_settings.props.gtk_font_name = font.to_string()

        misc.set_theme(SETTINGS['theme'])

        self.builder = Gtk.Builder()
        self.builder.set_translation_domain(GETTEXT_PACKAGE)
        self.builder.add_from_file(os.path.join(WORK_DIR, 'GameConqueror.ui'))

        self.main_window = self.builder.get_object('MainWindow')
        self.main_window.set_title('GameConqueror %s' % (VERSION,))
        self.about_dialog = self.builder.get_object('AboutDialog')
        # set version
        self.about_dialog.set_version(VERSION)
        self.valuehelp_window = self.builder.get_object('ValueHelp_Window')
        self.datatypehelp_window = self.builder.get_object('DataTypeHelp_Window')
        self.init_datatypehelp()

        self.process_list_dialog = self.builder.get_object('ProcessListDialog')
        self.addcheat_dialog = self.builder.get_object('AddCheatDialog')

        # init settings dialog
        self.settings_dialog = self.builder.get_object('SettingsDialog')
        self.theme_radiobuttons = {'system': self.builder.get_object('ThemeSystem_RadioButton'),
                                   'dark': self.builder.get_object('ThemeDark_RadioButton'),
                                   'light': self.builder.get_object('ThemeLight_RadioButton')}
        # signals are not connected yet, so this does not save the settings
        self.theme_radiobuttons[SETTINGS['theme']].set_active(True)
        self.startup_language = SETTINGS['language']
        self.language_restart_label = self.builder.get_object('LanguageRestart_Label')
        self.language_combobox = self.builder.get_object('Language_ComboBoxText')
        misc.combobox_open_on_click(self.language_combobox)
        self.language_combobox.append('system', _('System language'))
        for language, name in LANGUAGES.items():
            self.language_combobox.append(language, name)
        self.language_combobox.set_active_id(SETTINGS['language'])

        self.valuehex_checkbutton = self.builder.get_object('CheatListValueHex_CheckButton')
        self.valuehex_checkbutton.set_active(SETTINGS['cheatlist_value_hex'])

        # init result columns, the shown ones first
        self.result_column_names = {'offset': _('Offset'), 'region_type': _('Region Type'),
                                    'previous': _('Previous')}
        # contents:                                  shown, title, name in RESULT_COLUMNS
        self.resultcolumns_liststore = Gtk.ListStore(bool,  str,   str)
        shown = SETTINGS['result_columns']
        for name in shown + [name for name in RESULT_COLUMNS if name not in shown]:
            self.resultcolumns_liststore.append([name in shown, self.result_column_names[name], name])
        self.resultcolumns_tv = self.builder.get_object('ResultColumns_TreeView')
        self.resultcolumns_tv.set_model(self.resultcolumns_liststore)
        misc.treeview_append_column(self.resultcolumns_tv, '', renderer_class=Gtk.CellRendererToggle,
                                    attributes=(('active', 0),),
                                    signals=(('toggled', self.resultcolumns_toggled_cb),))
        misc.treeview_append_column(self.resultcolumns_tv, '', attributes=(('text', 1),))
        # a dragged row is first inserted at its new place and then deleted at the old one
        self.resultcolumns_liststore.connect('row-deleted', self.resultcolumns_changed_cb)
        self.resultcolumns_liststore.connect('rows-reordered', self.resultcolumns_changed_cb)
        self.resultcolumns_tv.get_selection().connect('changed', self.update_resultcolumns_buttons)
        self.resultcolumns_tv.set_cursor(0)

        # init memory editor
        self.memoryeditor_window = self.builder.get_object('MemoryEditor_Window')
        self.memoryeditor_hexview = HexView(self.read_editor_memory, self.write_editor_memory)
        self.builder.get_object('MemoryEditor_Hex_Box').pack_start(self.memoryeditor_hexview, True, True, 0)
        self.memoryeditor_hexview.show_all()
        self.memoryeditor_codeview = CodeView(self.read_editor_memory)
        self.builder.get_object('MemoryEditor_Code_Box').pack_start(self.memoryeditor_codeview, True, True, 0)
        self.memoryeditor_codeview.show_all()
        self.memoryeditor_address = None # the selected one
        self.memoryeditor_address_entry = self.builder.get_object('MemoryEditor_Address_Entry')
        self.memoryeditor_region_label = self.builder.get_object('MemoryEditor_Region_Label')
        self.memoryeditor_values_label = self.builder.get_object('MemoryEditor_Values_Label')
        self.memoryeditor_region_label.override_font(Pango.FontDescription('Monospace'))
        self.memoryeditor_hexview.connect('address-selected', self.memoryeditor_address_selected_cb)
        self.memoryeditor_codeview.connect('address-selected', self.memoryeditor_address_selected_cb)
        self.memoryeditor_hexview.connect('refreshed', self.update_memoryeditor_values)

        # init the inputs of the memory editor that add an address to the cheat list
        self.memoryeditor_add_address_input = self.builder.get_object('MemoryEditor_AddAddress_Input')
        self.memoryeditor_add_address_input.override_font(Pango.FontDescription('Monospace'))
        self.memoryeditor_add_description_input = self.builder.get_object('MemoryEditor_AddDescription_Input')
        self.memoryeditor_add_signed_checkbutton = self.builder.get_object('MemoryEditor_AddSigned_CheckButton')
        self.memoryeditor_add_length_label = self.builder.get_object('MemoryEditor_AddLength_Label')
        self.memoryeditor_add_length_spinbutton = self.builder.get_object('MemoryEditor_AddLength_SpinButton')
        self.memoryeditor_add_type_combobox = self.builder.get_object('MemoryEditor_AddType_ComboBoxText')
        misc.combobox_open_on_click(self.memoryeditor_add_type_combobox)
        for entry in MEMORY_TYPES:
            if not entry.startswith('uint'): # there is a checkbox for them
                self.memoryeditor_add_type_combobox.append_text(entry)
        self.set_memoryeditor_add_type(SETTINGS['lock_data_type'])
        self.memoryeditor_display_type_combobox = self.builder.get_object('MemoryEditor_DisplayType_ComboBoxText')
        misc.combobox_open_on_click(self.memoryeditor_display_type_combobox)

        self.found_count_label = self.builder.get_object('FoundCount_Label')
        self.process_label = self.builder.get_object('Process_Label')
        self.value_input = self.builder.get_object('Value_Input')
        # these are only visible if a scan type needs two values
        self.value2_input = self.builder.get_object('Value2_Input')
        self.value_and_label = self.builder.get_object('ValueAnd_Label')
        
        self.scanoption_frame = self.builder.get_object('ScanOption_Frame')
        self.scanprogress_progressbar = self.builder.get_object('ScanProgress_ProgressBar')
        # themes draw the bar only a few pixels high, and only CSS can change that
        css = Gtk.CssProvider()
        css.load_from_data(('#ScanProgress_ProgressBar trough, #ScanProgress_ProgressBar progress'
                            ' { min-height: %dpx; }'
                            # themes may round the button, so it is an oval unless it is square
                            '#NewTab_Button { min-width: %dpx; min-height: %dpx; padding: 0; }'
                            # themes may fill the checkbox of a selected row with the selection
                            # color, so it is invisible, or looks checked in an unfocused window
                            'treeview.view check:selected'
                            ' { background-color: transparent; border-color: currentColor; }'
                            % (PROGRESSBAR_HEIGHT, NEWTAB_BUTTON_SIZE, NEWTAB_BUTTON_SIZE)).encode())
        Gtk.StyleContext.add_provider_for_screen(self.main_window.get_screen(), css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.builder.get_object('Logo_Image').set_from_pixbuf(
            GdkPixbuf.Pixbuf.new_from_file_at_size(os.path.join(WORK_DIR, 'GameConqueror_72x72.png'),
                                                   LOGO_SIZE, LOGO_SIZE))
        self.input_box = self.builder.get_object('Value_Input')

        self.scan_button = self.builder.get_object('Scan_Button')
        self.stop_button = self.builder.get_object('Stop_Button')
        self.reset_button = self.builder.get_object('Reset_Button')
        self.undo_button = self.builder.get_object('Undo_Button')
        self.scantabs_notebook = self.builder.get_object('ScanTabs_Notebook')

        ###
        # the scan types depend on the state of the current tab, see update_scan_types
        self.scan_type_combobox = self.builder.get_object('ScanType_ComboBoxText')
        misc.combobox_open_on_click(self.scan_type_combobox)
        self.listed_scan_types = []

        ###
        # Set scan data type
        self.scan_data_type_combobox = self.builder.get_object('ScanDataType_ComboBoxText')
        misc.combobox_open_on_click(self.scan_data_type_combobox)
        for entry in SCAN_VALUE_TYPES:
            self.scan_data_type_combobox.append_text(entry)
        misc.combobox_indent_options(self.scan_data_type_combobox, SCAN_VALUE_TYPES)
        # apply setting
        misc.combobox_set_active_item(self.scan_data_type_combobox, SETTINGS['scan_data_type'])

        ###
        # set search scope
        self.search_scope_scale = self.builder.get_object('SearchScope_Scale')
        self.search_scope_label = self.builder.get_object('SearchScope_Value_Label')
        self.search_scope_description_label = self.builder.get_object('SearchScope_Description_Label')
        # apply setting
        self.search_scope_scale.set_value(SETTINGS['search_scope'])

        ###
        # set address range
        self.region_summary_id = None # of the pending update
        self.region_summary_label = self.builder.get_object('RegionSummary_Label')
        self.scan_range_inputs = (self.builder.get_object('ScanRangeStart_Input'),
                                  self.builder.get_object('ScanRangeStop_Input'))
        for entry in self.scan_range_inputs:
            entry.override_font(Pango.FontDescription('Monospace'))
        self.set_scan_range(*DEFAULT_SCAN_RANGE)
        # signals are not connected yet, so show the initial value explicitly
        self.SearchScope_Scale_value_changed_cb(self.search_scope_scale)

        # init scanresult treeview
        # we may need a cell data func here
        # its model belongs to the current scan tab, see switch_to_tab
        self.scanresult_tv = self.builder.get_object('ScanResult_TreeView')
        # init columns
        misc.treeview_append_column(self.scanresult_tv, _('Address'), 0, hex_col=0,
                                    attributes=(('text',0),),
                                    properties = (('family', 'monospace'),)
                                   )
        misc.treeview_append_column(self.scanresult_tv, _('Value'), 1,
                                    data_func=self.scanresult_value_data_func,
                                    attributes=(('text',1),),
                                    properties = (('family', 'monospace'),)
                                   )
        self.result_columns = {}
        columns = {'offset': (4, 4), 'region_type': (5, None), 'previous': (10, None)}
        # Add the columns in the order of the setting. The window is visible already, and GTK
        # warns about the header size if a column is moved before the first layout.
        shown = SETTINGS['result_columns']
        for name in shown + [name for name in columns if name not in shown]:
            col, hex_col = columns[name]
            self.result_columns[name] = misc.treeview_append_column(
                self.scanresult_tv, self.result_column_names[name], col, hex_col=hex_col,
                attributes=(('text', col),), properties=(('family', 'monospace'),))
        self.arrange_result_columns()

        # the color of changed values follows the theme
        self.scanresult_tv.connect('style-updated', self.scanresult_style_updated_cb)
        self.scanresult_style_updated_cb(self.scanresult_tv)

        # init CheatList TreeView
        self.cheatlist_tv = self.builder.get_object('CheatList_TreeView')
        # cheatlist contents:                    locked, description, addr,                type, value, valid
        self.cheatlist_liststore = Gtk.ListStore(bool,   str,         GObject.TYPE_UINT64, str,  str,   bool)
        self.cheatlist_tv.set_model(self.cheatlist_liststore)
        self.cheatlist_editing = False
        # Lock
        misc.treeview_append_column(self.cheatlist_tv, _('Lock'), 0
                                        ,renderer_class = Gtk.CellRendererToggle
                                        ,attributes = (('active',0),)
                                        ,properties = (('activatable', True)
                                                      ,('radio', False)
                                                      ,('inconsistent', False)) 
                                        ,signals = (('toggled', self.cheatlist_toggle_lock_cb),)
                                   )
        # Description
        misc.treeview_append_column(self.cheatlist_tv, _('Description'), 1
                                        ,attributes = (('text',1),)
                                        ,properties = (('editable', True),)
                                        ,signals = (('edited', self.cheatlist_edit_description_cb),
                                                    ('editing-started', self.cheatlist_edit_start),
                                                    ('editing-canceled', self.cheatlist_edit_cancel),)
                                   )
        # Address
        misc.treeview_append_column(self.cheatlist_tv, _('Address'), 2, hex_col=2
                                        ,attributes = (('text',2),)
                                        ,properties = (('family', 'monospace'),)
                                   )
        # Type
        misc.treeview_append_column(self.cheatlist_tv, _('Type'), 3
                                        ,renderer_class = Gtk.CellRendererCombo
                                        ,attributes = (('text',3),)
                                        ,properties = (('editable', True)
                                                      ,('has-entry', False)
                                                      ,('model', misc.build_simple_str_liststore(MEMORY_TYPES))
                                                      ,('text-column', 0))
                                        ,signals = (('edited', self.cheatlist_edit_type_cb),
                                                    ('editing-started', self.cheatlist_edit_start),
                                                    ('editing-canceled', self.cheatlist_edit_cancel),)
                                   )
        # Value (hex), it is made from the type and the value
        self.cheatlist_valuehex_column = misc.treeview_append_column(self.cheatlist_tv, _('Value (hex)'), 4
                                        ,data_func = self.cheatlist_valuehex_data_func
                                        ,properties = (('editable', True)
                                                      ,('family', 'monospace'))
                                        ,signals = (('edited', self.cheatlist_edit_valuehex_cb),
                                                    ('editing-started', self.cheatlist_edit_start),
                                                    ('editing-canceled', self.cheatlist_edit_cancel),)
                                   )
        self.cheatlist_valuehex_column.set_visible(SETTINGS['cheatlist_value_hex'])
        # Value 
        misc.treeview_append_column(self.cheatlist_tv, _('Value'), 4
                                        ,attributes = (('text',4),)
                                        ,properties = (('editable', True)
                                                      ,('family', 'monospace'))
                                        ,signals = (('edited', self.cheatlist_edit_value_cb),
                                                    ('editing-started', self.cheatlist_edit_start),
                                                    ('editing-canceled', self.cheatlist_edit_cancel),)
                                   )

        # init ProcessList
        self.processfilter_input = self.builder.get_object('ProcessFilter_Input')
        self.userfilter_input = self.builder.get_object('UserFilter_Input')
        # both lists show the same rows, but the first one only those of applications
        self.processlist_notebook = self.builder.get_object('ProcessList_Notebook')
        self.applicationlist_tv = self.builder.get_object('ApplicationList_TreeView')
        self.processlist_tv = self.builder.get_object('ProcessList_TreeView')
        self.process_icons = processlist.IconLoader(PROCESS_ICON_SIZE)
        # processlist contents:                    pid, user, name, command, icon,             is application
        self.processlist_liststore = Gtk.ListStore(int, str,  str,  str,     GdkPixbuf.Pixbuf, bool)
        self.processlist_rows = [] # the same contents, which are slow to read from there
        for tv, only_apps in ((self.applicationlist_tv, True), (self.processlist_tv, False)):
            self.init_processlist_treeview(tv, only_apps)

        # get list of things to be disabled during scan
        # the undo button is not one of them, since it may have to stay disabled after it
        self.disablelist = [self.cheatlist_tv,
                            self.scantabs_notebook,
                            self.scanresult_tv,
                            self.builder.get_object('SelectProcess_Button'),
                            self.value_input,
                            self.value2_input,
                            self.scan_type_combobox,
                            self.scan_data_type_combobox,
                            self.reset_button,
                            self.builder.get_object('buttonGrid'),
                            self.memoryeditor_window]


        # init AddCheatDialog
        self.addcheat_address_input = self.builder.get_object('Address_Input')
        self.addcheat_address_input.override_font(gi.repository.Pango.FontDescription("Monospace"))

        self.addcheat_description_input = self.builder.get_object('Description_Input')
        self.addcheat_length_spinbutton = self.builder.get_object('Length_SpinButton')

        self.addcheat_type_combobox = self.builder.get_object('Type_ComboBoxText')
        for entry in MEMORY_TYPES:
            self.addcheat_type_combobox.append_text(entry)
        misc.combobox_set_active_item(self.addcheat_type_combobox, SETTINGS['lock_data_type'])
        self.Type_ComboBoxText_changed_cb(self.addcheat_type_combobox)


        # init popup menu for scanresult
        self.scanresult_popup = Gtk.Menu()
        misc.menu_append_item(self.scanresult_popup, _('Add to cheat list'), self.scanresult_popup_cb, 'add_to_cheat_list')
        misc.menu_append_item(self.scanresult_popup, _('Browse this address'), self.scanresult_popup_cb, 'browse_this_address')
        misc.menu_append_item(self.scanresult_popup, _('Scan for this address'), self.scanresult_popup_cb, 'scan_for_this_address')
        misc.menu_append_item(self.scanresult_popup, _('Remove this match'), self.scanresult_delete_selected_matches)
        self.scanresult_popup.show_all()

        # init popup menu for cheatlist
        self.cheatlist_popup = Gtk.Menu()
        misc.menu_append_item(self.cheatlist_popup, _('Browse this address'), self.cheatlist_popup_cb, 'browse_this_address')
        misc.menu_append_item(self.cheatlist_popup, _('Copy address'), self.cheatlist_popup_cb, 'copy_address')
        misc.menu_append_item(self.cheatlist_popup, _('Remove this entry'), self.cheatlist_popup_cb, 'remove_entry')
        self.cheatlist_popup.show_all()

        # init popup menu for scan tabs
        self.scantab_popup = Gtk.Menu()
        self.scantab_popup_tab = None # the tab it was opened for
        misc.menu_append_item(self.scantab_popup, _('Rename tab'), self.scantab_popup_cb, 'rename')
        misc.menu_append_item(self.scantab_popup, _('Close tab'), self.scantab_popup_cb, 'close')
        self.scantab_popup.show_all()

        self.builder.connect_signals(self)
        self.main_window.connect('destroy', self.exit)
        self.main_window.connect('key-press-event', self.main_window_key_press_event_cb)

        ###########################
        # init others (backend, flag...)
        self.pid = 0 # target pid
        self.maps = []
        self.unreadable_regions = [] # of the target process, as found by the scans of all tabs
        self.is_scanning = False
        self.exit_flag = False # currently for data_worker only, other 'threads' may also use this flag

        self.backend = Scanmem(os.path.join(LIBDIR, 'libscanmem.so.1'))
        self.command_lock = threading.RLock()
        self.progress_watcher_id = None

        # init scan tabs, this needs the backend
        # the order of the tabs is only known by the notebook, since they can be dragged
        self.scan_tabs = {} # notebook page -> ScanTab
        self.scan_tab_counter = 0 # for the default names
        self.current_tab = None
        self.add_tab()

        self.check_backend_version()
        GLib.timeout_add(DATA_WORKER_INTERVAL, self.data_worker)

    # these belong to the current tab

    @property
    def scanresult_liststore(self):
        return self.current_tab.liststore

    @property
    def is_first_scan(self):
        return self.current_tab.is_first_scan

    @is_first_scan.setter
    def is_first_scan(self, value):
        self.current_tab.is_first_scan = value

    ###########################
    # GUI callbacks

    # Memory editor

    def MemoryEditor_DisplayType_changed_cb(self, combobox, data=None):
        self.memoryeditor_hexview.display_type = combobox.get_active_text()

    def MemoryEditor_Button_clicked_cb(self, button, data=None):
        if self.pid == 0:
            self.show_error(_('Please select a process'))
            return
        self.browse_memory()
        return True

    def MemoryEditor_Handle_Address_cb(self, widget, data=None):
        txt = self.memoryeditor_address_entry.get_text().strip()
        if txt == '':
            return
        try:
            addr = misc.parse_address(txt, MAX_ADDRESS)
        except ValueError:
            self.show_error(_('Invalid address'))
            return
        self.browse_memory(addr)

    # the length input is only for types without a fixed size, and the checkbox only for integers
    def MemoryEditor_AddType_changed_cb(self, combobox, data=None):
        typestr = combobox.get_active_text()
        self.memoryeditor_add_signed_checkbutton.set_visible(typestr.startswith('int'))
        self.memoryeditor_add_length_label.set_visible(typestr not in TYPESIZES)
        self.memoryeditor_add_length_spinbutton.set_visible(typestr not in TYPESIZES)

    def MemoryEditor_Add_cb(self, widget, data=None):
        typestr = self.memoryeditor_add_type_combobox.get_active_text()
        if typestr.startswith('int') and not self.memoryeditor_add_signed_checkbutton.get_active():
            typestr = 'u' + typestr
        if self.add_address_to_cheat_list(self.memoryeditor_add_address_input.get_text(), typestr,
                                          self.memoryeditor_add_length_spinbutton.get_value_as_int(),
                                          self.memoryeditor_add_description_input.get_text()):
            # the next address is probably something else
            self.memoryeditor_add_description_input.set_text('')

    # Manually add cheat

    def ConfirmAddCheat_Button_clicked_cb(self, button, data=None):
        if not self.add_address_to_cheat_list(self.addcheat_address_input.get_text(),
                                              self.addcheat_type_combobox.get_active_text(),
                                              self.addcheat_length_spinbutton.get_value_as_int(),
                                              self.addcheat_description_input.get_text()):
            return False
        self.addcheat_dialog.hide()
        return True

    def CloseAddCheat_Button_clicked_cb(self, button, data=None):
        self.addcheat_dialog.hide()
        return True

    # Main window

    def ManuallyAddCheat_Button_clicked_cb(self, button, data=None):
        self.addcheat_dialog.show()
        return True

    def RemoveAllCheat_Button_clicked_cb(self, button, data=None):
        self.cheatlist_liststore.clear()
        return True

    def LoadCheat_Button_clicked_cb(self, button, data=None):
        dialog = Gtk.FileChooserDialog(title=_("Open.."),
                                       transient_for=self.main_window,
                                       action=Gtk.FileChooserAction.OPEN,
                                       buttons=(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                                Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        dialog.set_default_response(Gtk.ResponseType.OK)

        response = dialog.run()
        if response == Gtk.ResponseType.OK:
            try:
                with open(dialog.get_filename(), 'r') as f:
                    obj = json.load(f)
                    for row in obj['cheat_list']:
                        self.add_to_cheat_list(row[2],row[4],row[3],row[1],True)
            except:
                pass
        dialog.destroy()
        return True

    def SaveCheat_Button_clicked_cb(self, button, data=None):
        dialog = Gtk.FileChooserDialog(title=_("Save.."),
                                       transient_for=self.main_window,
                                       action=Gtk.FileChooserAction.SAVE,
                                       buttons=(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                                Gtk.STOCK_SAVE, Gtk.ResponseType.OK))
        dialog.set_default_response(Gtk.ResponseType.OK)
        dialog.set_do_overwrite_confirmation(True)

        response = dialog.run()
        if response == Gtk.ResponseType.OK:
            try:
                with open(dialog.get_filename(), 'w') as f:
                    obj = {'cheat_list' : [list(i) for i in self.cheatlist_liststore]}
                    json.dump(obj, f);
            except:
                pass
        dialog.destroy()
        return True

    def SearchScope_Scale_value_changed_cb(self, scale, data=None):
        search_scope = int(scale.get_value())
        self.search_scope_label.set_text(SEARCH_SCOPE_NAMES[search_scope])
        self.search_scope_description_label.set_text(SEARCH_SCOPE_DESCRIPTIONS[search_scope])
        self.queue_region_summary_update()

    def ScanRange_Input_changed_cb(self, entry, data=None):
        self.queue_region_summary_update()

    def ScanRange_Input_focus_out_event_cb(self, entry, event, data=None):
        is_stop = entry is self.scan_range_inputs[1]
        if entry.get_text().strip() == '':
            entry.set_text(self.format_address(DEFAULT_SCAN_RANGE[is_stop]))
        else:
            try:
                entry.set_text(self.format_address(misc.parse_address(entry.get_text(), MAX_ADDRESS)))
            except ValueError:
                pass # keep it so that it can be corrected
        return False

    def ChooseRegion_Button_clicked_cb(self, button, data=None):
        if self.pid == 0:
            self.show_error(_('Please select a process'))
            return
        self.choose_region()

    def FullRange_Button_clicked_cb(self, button, data=None):
        self.set_scan_range(*DEFAULT_SCAN_RANGE)

    def ScanType_ComboBoxText_changed_cb(self, combobox, data=None):
        # there is no active scan type while the list is being replaced
        if combobox.get_active_id() is not None:
            self.update_value_input()
            self.focus_value_input()

    def ScanDataType_ComboBoxText_changed_cb(self, combobox, data=None):
        self.update_scan_types(self.scan_type_combobox.get_active_id())

    def Value_Input_activate_cb(self, entry, data=None):
        self.do_scan()
        return True

    def ScanResult_TreeView_popup_menu_cb(self, widget, data=None):
        pathlist = self.scanresult_tv.get_selection().get_selected_rows()[1]
        if len(pathlist):
            self.scanresult_popup.popup(None, None, None, None, 0, 0)
            return True
        return False

    # deselect all rows if the empty space of `treeview` is clicked
    def deselect_on_empty_click(self, treeview, event):
        # Ctrl and Shift extend the selection, so they keep it
        modifiers = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        # the column headers have their own windows
        if (event.button == 1 and not event.state & modifiers
                and event.window == treeview.get_bin_window()
                and treeview.get_path_at_pos(int(event.x), int(event.y)) is None):
            treeview.get_selection().unselect_all()

    def ScanResult_TreeView_button_press_event_cb(self, widget, event, data=None):
        self.deselect_on_empty_click(self.scanresult_tv, event)
        # add to cheat list
        (model, pathlist) = self.scanresult_tv.get_selection().get_selected_rows()
        if event.button == 1 and event.get_click_count()[1] > 1: # left double click
            for path in pathlist:
                (addr, value, typestr) = model.get(model.get_iter(path), 0, 1, 2)
                self.add_to_cheat_list(addr, value, typestr)
        elif event.button == 3: # right click
            path = self.scanresult_tv.get_path_at_pos(int(event.x),int(event.y))
            if path is not None:
                self.scanresult_popup.popup(None, None, None, None, event.button, event.get_time())
                return path[0] in pathlist
        return False

    def CheatList_TreeView_button_press_event_cb(self, widget, event, data=None):
        self.deselect_on_empty_click(self.cheatlist_tv, event)
        if event.button == 3: # right click
            pathlist = self.cheatlist_tv.get_selection().get_selected_rows()[1]
            path = self.cheatlist_tv.get_path_at_pos(int(event.x),int(event.y))
            if path is not None:
                self.cheatlist_popup.popup(None, None, None, None, event.button, event.get_time())
                return path[0] in pathlist
        return False

    def CheatList_TreeView_popup_menu_cb(self, widget, data=None):
        pathlist = self.cheatlist_tv.get_selection().get_selected_rows()[1]
        if len(pathlist):
            self.cheatlist_popup.popup(None, None, None, None, 0, 0)
            return True
        return False

    def Scan_Button_clicked_cb(self, button, data=None):
        self.do_scan()
        return True

    def Stop_Button_clicked_cb(self, button, data=None):
        self.backend.set_stop_flag(True)
        return True

    def Reset_Button_clicked_cb(self, button, data=None):
        self.reset_scan()
        return True

    def Undo_Button_clicked_cb(self, button, data=None):
        self.undo_scan()
        return True

    def NewTab_Button_clicked_cb(self, button, data=None):
        self.add_tab()
        return True

    def ScanTabs_Notebook_switch_page_cb(self, notebook, page, page_num, data=None):
        # This is called before the notebook changes its current page.
        # It also happens while the window is destroyed, when the backend is gone.
        if not self.exit_flag:
            self.switch_to_tab(self.scan_tabs[page])

    def Logo_EventBox_button_release_event_cb(self, widget, data=None):
        self.about_dialog.run()
        self.about_dialog.hide()
        return True

    # Settings, they are saved immediately. All but the language are also applied immediately

    def Settings_Button_clicked_cb(self, button, data=None):
        self.settings_dialog.run()
        self.settings_dialog.hide()
        return True

    def Theme_RadioButton_toggled_cb(self, radiobutton, data=None):
        # this is also called for the button that is switched off
        if not radiobutton.get_active():
            return
        for theme, button in self.theme_radiobuttons.items():
            if button is radiobutton:
                SETTINGS['theme'] = theme
        misc.set_theme(SETTINGS['theme'])
        self.save_settings()

    def Language_ComboBoxText_changed_cb(self, combobox, data=None):
        SETTINGS['language'] = combobox.get_active_id()
        self.language_restart_label.set_visible(SETTINGS['language'] != self.startup_language)
        self.save_settings()

    def resultcolumns_toggled_cb(self, cell, path):
        self.resultcolumns_liststore[path][0] = not self.resultcolumns_liststore[path][0]
        self.resultcolumns_changed_cb()

    def ResultColumnUp_Button_clicked_cb(self, button, data=None):
        self.move_resultcolumn(-1)

    def ResultColumnDown_Button_clicked_cb(self, button, data=None):
        self.move_resultcolumn(1)

    def move_resultcolumn(self, offset):
        model, iter = self.resultcolumns_tv.get_selection().get_selected()
        if iter is None:
            return
        pos = model.get_path(iter)[0] + offset
        if 0 <= pos < len(model):
            model.swap(iter, model.get_iter(pos))

    def update_resultcolumns_buttons(self, *args):
        model, iter = self.resultcolumns_tv.get_selection().get_selected()
        pos = None if iter is None else model.get_path(iter)[0]
        self.builder.get_object('ResultColumnUp_Button').set_sensitive(pos is not None and pos > 0)
        self.builder.get_object('ResultColumnDown_Button').set_sensitive(pos is not None and pos < len(model) - 1)

    def resultcolumns_changed_cb(self, *args):
        self.update_resultcolumns_buttons()
        SETTINGS['result_columns'] = [name for shown, title, name in self.resultcolumns_liststore if shown]
        self.arrange_result_columns()
        self.update_previous_values()
        self.save_settings()

    def CheatListValueHex_CheckButton_toggled_cb(self, checkbutton, data=None):
        SETTINGS['cheatlist_value_hex'] = checkbutton.get_active()
        self.cheatlist_valuehex_column.set_visible(SETTINGS['cheatlist_value_hex'])
        self.save_settings()

    # not modal, so it can stay open while typing in the value input
    def ValueHelp_Button_clicked_cb(self, button, data=None):
        self.valuehelp_window.present()

    # not modal either, so a type can be selected while reading
    def DataTypeHelp_Button_clicked_cb(self, button, data=None):
        self.datatypehelp_window.present()

    def helpwindow_key_press_event_cb(self, window, event, data=None):
        pressedkey = Gdk.keyval_name(event.keyval)
        if pressedkey == 'Escape' or \
           (pressedkey == 'w' and (event.state & Gdk.ModifierType.CONTROL_MASK)):
            window.hide()

    def init_datatypehelp(self):
        grid = self.builder.get_object('DataTypeHelp_Grid')

        def add_row(row, texts, level=0, bold=False):
            for column, text in enumerate(texts):
                label = Gtk.Label(label=text, xalign=0, yalign=0)
                if column == 0:
                    label.set_margin_start(level * 20)
                if column == 0 or bold:
                    attributes = Pango.AttrList()
                    attributes.insert(Pango.attr_weight_new(Pango.Weight.BOLD))
                    label.set_attributes(attributes)
                grid.attach(label, column, row, 1, 1)

        add_row(0, (_('Data type'), _('Other names'), _('Description')), bold=True)
        for row, (name, level) in enumerate(SCAN_VALUE_TYPES.items(), 1):
            aliases, description = SCAN_VALUE_TYPES_HELP[name]
            if '%s' in description:
                bits = 8 * TYPESIZES[name]
                # from the lowest signed to the highest unsigned number
                description = description % (_('%s to %s') % (
                    '-' + self.format_count(1 << (bits - 1)), self.format_count((1 << bits) - 1)),)
            add_row(row, (name, aliases, description), level)
        grid.show_all()

    # Process list

    def ProcessFilter_Input_changed_cb(self, widget, data=None):
        self.ProcessList_Refilter_Generic()

    def UserFilter_Input_changed_cb(self, widget, data=None):
        self.ProcessList_Refilter_Generic()

    def ProcessList_Refilter_Generic(self):
        for tv in (self.applicationlist_tv, self.processlist_tv):
            tv.get_model().get_model().refilter()
            tv.set_cursor(0)

    def ProcessList_Notebook_switch_page_cb(self, notebook, page, page_num, data=None):
        # a row may have been selected that the other list does not have
        self.get_current_processlist().set_cursor(0)

    def ProcessList_TreeView_query_tooltip_cb(self, treeview, x, y, keyboard_mode, tooltip, data=None):
        (is_row, _x, _y, model, path, iter) = treeview.get_tooltip_context(x, y, keyboard_mode)
        if not is_row:
            return False
        command = model.get_value(iter, 3)
        if not command:
            return False
        if len(command) > TOOLTIP_MAX_CHARS:
            command = command[:TOOLTIP_MAX_CHARS] + '…'
        tooltip.set_text(command)
        treeview.set_tooltip_row(tooltip, path)
        return True

    def ProcessList_TreeView_row_activated_cb(self, treeview, path, view_column, data=None):
        if self.select_process_of_list(treeview):
            self.process_list_dialog.response(Gtk.ResponseType.CANCEL)
            return True
        return False

    def SelectProcess_Button_clicked_cb(self, button, data=None):
        self.processlist_liststore.clear()
        self.processlist_rows = []
        processes = processlist.ProcessList()
        self.update_processlist(processes)
        if not any(is_app for (*_row, is_app) in self.processlist_rows):
            self.processlist_notebook.set_current_page(
                self.processlist_notebook.page_num(self.processlist_tv.get_parent()))
        self.ProcessList_Refilter_Generic()
        self.processfilter_input.grab_focus()
        self.process_list_dialog.show()
        timer = GLib.timeout_add(PROCESS_LIST_INTERVAL, self.update_processlist, processes)
        while True:
            res = self.process_list_dialog.run()
            if res == Gtk.ResponseType.OK: # -5
                if self.select_process_of_list(self.get_current_processlist()):
                    break
                self.show_error(_('Please select a process'))
            else: # for None and Cancel
                break
        GLib.source_remove(timer)
        self.process_list_dialog.hide()
        return True

    #######################
    # customed callbacks
    # (i.e. not standard event names are used)

    # Callback to hide window when 'X' button is pressed
    def hide_window_on_delete_event_cb(self, widget, event, data=None):
        widget.hide()
        return True

    # Memory editor

    def memoryeditor_address_selected_cb(self, view, addr):
        self.memoryeditor_address = addr
        self.memoryeditor_add_address_input.set_text('%X' % (addr,))
        self.update_memoryeditor_values()

    def memoryeditor_key_press_event_cb(self, window, event, data=None):
        pressedkey = Gdk.keyval_name(event.keyval)
        if pressedkey == 'w' and (event.state & Gdk.ModifierType.CONTROL_MASK):
            self.memoryeditor_window.hide()
        elif pressedkey == 'Escape':
            # the first press only cancels what was typed into the table
            if self.memoryeditor_hexview.cancel_edit():
                return True
            self.memoryeditor_window.hide()

    # Manually add cheat

    def focus_on_next_widget_cb(self, widget, data=None):
        widget.get_toplevel().child_focus(Gtk.DirectionType.TAB_FORWARD)
        return True

    def Type_ComboBoxText_changed_cb(self, combo_box):
        data_type = combo_box.get_active_text()
        if data_type in TYPESIZES:
            self.addcheat_length_spinbutton.set_value(TYPESIZES[data_type])
            self.addcheat_length_spinbutton.set_sensitive(False)
        else:
            self.addcheat_length_spinbutton.set_sensitive(True)

    # Main window

    def main_window_key_press_event_cb(self, window, event, data=None):
        pressedkey = Gdk.keyval_name(Gdk.keyval_to_lower(event.keyval))
        modifiers = event.state & Gtk.accelerator_get_default_mod_mask()
        if modifiers == 0 and pressedkey == 'F2':
            action = lambda: self.rename_tab(self.current_tab)
        elif modifiers != Gdk.ModifierType.CONTROL_MASK:
            return False
        elif pressedkey == 't':
            action = self.add_tab
        elif pressedkey == 'w':
            action = lambda: self.close_tab(self.current_tab)
        elif pressedkey in {'Page_Up', 'KP_Page_Up'}:
            action = self.scantabs_notebook.prev_page
        elif pressedkey in {'Page_Down', 'KP_Page_Down'}:
            action = self.scantabs_notebook.next_page
        else:
            return False
        # the backend can only work on one tab at a time
        if not self.is_scanning:
            action()
        return True

    # The left button must be passed on to the notebook, which needs it for
    # switching and dragging tabs
    def scantab_button_press_event_cb(self, eventbox, event, tab):
        tab.rename_on_release = (event.button == 1 and event.type == Gdk.EventType._2BUTTON_PRESS)
        if event.button == 3 and event.type == Gdk.EventType.BUTTON_PRESS:
            self.scantab_popup_tab = tab
            self.scantab_popup.popup(None, None, None, None, event.button, event.get_time())
            return True
        return False

    # A press may start a drag, and a dialog opened before the release would
    # leave the tab stuck to the pointer. So wait until the notebook has seen it.
    def scantab_button_release_event_cb(self, eventbox, event, tab):
        if event.button == 1 and tab.rename_on_release:
            tab.rename_on_release = False
            GLib.idle_add(self.rename_tab, tab)
        return False

    def scantab_popup_cb(self, menuitem, data=None):
        if data == 'rename':
            self.rename_tab(self.scantab_popup_tab)
        elif data == 'close':
            self.close_tab(self.scantab_popup_tab)
        return True

    def cheatlist_edit_start(self, a, b, c):
        self.cheatlist_editing = True
    def cheatlist_edit_cancel(self, a):
        self.cheatlist_editing = False

    def scanresult_style_updated_cb(self, treeview, data=None):
        is_dark = misc.has_dark_theme(treeview)
        self.changed_color = CHANGED_COLOR_ON_DARK if is_dark else CHANGED_COLOR_ON_LIGHT

    # mark the values that changed since the last scan (callback for TreeView)
    def scanresult_value_data_func(self, column, cell, model, iter, data=None):
        changed = model.get_value(iter, 9)
        cell.set_property('weight', Pango.Weight.BOLD if changed else Pango.Weight.NORMAL)
        # selected rows keep the text color that fits their background
        if changed and not self.scanresult_tv.get_selection().iter_is_selected(iter):
            cell.set_property('foreground', self.changed_color)
        else:
            cell.set_property('foreground-set', False)

    def scanresult_delete_selected_matches(self, menuitem, data=None):
        (model, pathlist) = self.scanresult_tv.get_selection().get_selected_rows()
        match_id_list = ','.join(str(model.get_value(model.get_iter(path), 6)) for path in pathlist)
        with self.command_lock:
            self.backend.send_command('delete {}'.format(match_id_list))
            self.update_scan_result()

    def scanresult_popup_cb(self, menuitem, data=None):
        (model, pathlist) = self.scanresult_tv.get_selection().get_selected_rows()
        if data == 'add_to_cheat_list':
            for path in reversed(pathlist):
                (addr, value, typestr) = model.get(model.get_iter(path), 0, 1, 2)
                self.add_to_cheat_list(addr, value, typestr)
            return True
        # the value as listed by the scan, since the live one may be missing
        (addr, typestr, value) = model.get(model.get_iter(pathlist[0]), 0, 2, 7)
        if data == 'browse_this_address':
            self.browse_value(addr, typestr, value)
            return True
        elif data == 'scan_for_this_address':
            self.scan_for_addr(addr)
            return True
        return False

    def value_input_key_press_event_cb(self, main_window, event, data=None):
        keycode = event.keyval
        pressedkey = Gdk.keyval_name(keycode)
        if pressedkey == 'j' and (event.state & Gdk.ModifierType.CONTROL_MASK):
            if self.cheatlist_tv.is_focus() == self.scanresult_tv.is_focus():
                self.scanresult_tv.grab_focus()
                self.scanresult_tv.set_cursor(0)
            else:
                self.value_input.grab_focus()

    def ScanResult_TreeView_key_press_event_cb(self, scanresult_tv, event, data=None):
        keycode = event.keyval
        pressedkey = Gdk.keyval_name(keycode)
        if pressedkey == 'Return':
            (model, pathlist) = self.scanresult_tv.get_selection().get_selected_rows()
            for path in reversed(pathlist):
                (addr, value, typestr) = model.get(model.get_iter(path), 0, 1, 2)
                self.add_to_cheat_list(addr, value, typestr)
        elif pressedkey in {'Delete', 'BackSpace'}:
            self.scanresult_delete_selected_matches(None)
        elif pressedkey == 'j' and (event.state & Gdk.ModifierType.CONTROL_MASK):
            self.cheatlist_tv.grab_focus()
            if self.cheatlist_tv.get_cursor()[0] is not None:
                curpos = self.cheatlist_tv.get_cursor()[0]
                valcol = self.cheatlist_tv.get_column(5)
                self.cheatlist_tv.set_cursor(curpos, valcol)

    def CheatList_TreeView_key_press_event_cb(self, cheatlist_tv, event, data=None):
        keycode = event.keyval
        pressedkey = Gdk.keyval_name(keycode)
        if pressedkey in {'Delete', 'BackSpace'}:
            (model, pathlist) = self.cheatlist_tv.get_selection().get_selected_rows()
            for path in reversed(pathlist):
                self.cheatlist_liststore.remove(model.get_iter(path))
        elif pressedkey == 'j' and (event.state & Gdk.ModifierType.CONTROL_MASK):
            self.scanresult_tv.grab_focus()
            if self.scanresult_tv.get_cursor()[0] is not None:
                self.scanresult_tv.set_cursor(0)

    def cheatlist_popup_cb(self, menuitem, data=None):
        self.cheatlist_editing = False
        (model, pathlist) = self.cheatlist_tv.get_selection().get_selected_rows()
        if data == 'remove_entry':
            for path in reversed(pathlist):
                self.cheatlist_liststore.remove(model.get_iter(path)) 
            return True
        (addr, typestr, value) = model.get(model.get_iter(pathlist[0]), 2, 3, 4)
        if data == 'browse_this_address':
            self.browse_value(addr, typestr, value)
            return True
        elif data == 'copy_address':
            addr = '%x' %(addr,)
            CLIPBOARD.set_text(addr, len(addr))
            return True
        return False

    def cheatlist_toggle_lock(self, row):
        if self.cheatlist_liststore[row][5]: # valid
            locked = self.cheatlist_liststore[row][0]
            locked = not locked
            self.cheatlist_liststore[row][0] = locked
        if locked:
            #TODO: check value(valid number & not overflow), if failed, unlock it and do nothing
            pass
        else:
            #TODO: update its value?
            pass
        return True

    def cheatlist_toggle_lock_cb(self, cellrenderertoggle, row_str, data=None):
        pathlist = self.cheatlist_tv.get_selection().get_selected_rows()[1]
        if not row_str:
            return True
        cur_row = int(row_str)
        # check if the current row is part of the selection
        found = False
        for path in pathlist:
            row = path[0]
            if row == cur_row:
                found = True
                break
        if not found:
            self.cheatlist_toggle_lock(cur_row)
            return True
        # the current row is part of the selection
        for path in pathlist:
            row = path[0]
            self.cheatlist_toggle_lock(row)
        return True

    def cheatlist_toggle_lock_flag_cb(self, cell, path, new_text, data=None):
        self.cheatlist_editing = False
        # currently only one lock flag is supported
        return True

    def cheatlist_edit_description_cb(self, cell, path, new_text, data=None):
        self.cheatlist_editing = False
        pathlist = self.cheatlist_tv.get_selection().get_selected_rows()[1]
        for path in pathlist:
            row = path[0]
            self.cheatlist_liststore[row][1] = new_text
        return True

    def cheatlist_edit_value_cb(self, cell, path, new_text, data=None):
        self.cheatlist_editing = False
        # ignore empty value
        if new_text == '':
            return True
        pathlist = self.cheatlist_tv.get_selection().get_selected_rows()[1]
        for path in pathlist:
            row = path[0]
            if not self.cheatlist_liststore[row][5]: #not valid
                continue
            self.set_cheatlist_value(row, new_text)
        return True

    def cheatlist_edit_valuehex_cb(self, cell, path, new_text, data=None):
        self.cheatlist_editing = False
        # ignore empty value
        if new_text == '':
            return True
        pathlist = self.cheatlist_tv.get_selection().get_selected_rows()[1]
        rows = [path[0] for path in pathlist if self.cheatlist_liststore[path][5]] # valid
        # the types of the rows may differ, so change nothing unless the value fits all of them
        try:
            values = [self.hex2value(typestr, new_text, value)
                      for (typestr, value) in (self.cheatlist_liststore[row][3:5] for row in rows)]
        except ValueError as e:
            self.show_error(str(e))
            return True
        for row, value in zip(rows, values):
            self.set_cheatlist_value(row, value)
        return True

    def set_cheatlist_value(self, row, new_value):
        self.cheatlist_liststore[row][4] = new_value
        if self.cheatlist_liststore[row][0]: # locked
            # data_worker will handle this
            pass
        else:
            (addr, typestr, value) = self.cheatlist_liststore[row][2:5]
            self.write_value(addr, typestr, value)

    # show the value in hexadecimal notation (callback for TreeView)
    def cheatlist_valuehex_data_func(self, column, cell, model, iter, data=None):
        (typestr, value, valid) = model.get(iter, 3, 4, 5)
        cell.set_property('text', self.value2hex(typestr, value) if valid else value)

    def cheatlist_edit_type_cb(self, cell, path, new_text, data=None):
        self.cheatlist_editing = False
        pathlist = self.cheatlist_tv.get_selection().get_selected_rows()[1]
        for path in pathlist:
            row = path[0]
            (addr, typestr, value) = self.cheatlist_liststore[row][2:5]
            if new_text == typestr:
                continue
            if new_text in {'bytearray', 'string'}:
                self.cheatlist_liststore[row][4] = self.bytes2value(new_text, self.read_memory(addr, self.get_type_size(typestr, value)))
            self.cheatlist_liststore[row][3] = new_text
            self.cheatlist_liststore[row][0] = False # unlock
        return True

    # Process list

    def processlist_filter_func(self, model, iter, only_apps):
        (user, name, command, is_app) = model.get(iter, 1, 2, 3, 5)
        if user is None or (only_apps and not is_app):
            return False # the row is still empty, or not for this list
        process_filter = self.processfilter_input.get_text().lower()
        return (process_filter in name.lower() or process_filter in command.lower()) and \
                self.userfilter_input.get_text().lower() in user.lower()

    ############################
    # core functions
    def save_settings(self):
        try:
            os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
            with open(SETTINGS_FILE, 'w') as f:
                json.dump({name: SETTINGS[name] for name in ('theme', 'language', 'result_columns',
                                                          'cheatlist_value_hex')}, f)
        except OSError as e:
            self.show_error(_('Cannot save the settings: %s') % (e,))

    def show_error(self, msg):
        dialog = Gtk.MessageDialog(transient_for=self.main_window,
                                   modal=True,
                                   message_type=Gtk.MessageType.ERROR,
                                   buttons=Gtk.ButtonsType.OK,
                                   text=msg)
        dialog.run()
        dialog.destroy()

    # scan tabs

    # add a tab after the existing ones and switch to it
    def add_tab(self):
        self.scan_tab_counter += 1
        tab = ScanTab(_('Scan %d') % (self.scan_tab_counter,),
                      self.backend.new_session(),
                      self.scan_data_type_combobox.get_active_text(),
                      self.search_scope_scale.get_value(),
                      [entry.get_text() for entry in self.scan_range_inputs])
        self.scan_tabs[tab.page] = tab

        # the first page is switched to right when it is added
        num = self.scantabs_notebook.append_page(tab.page, self.build_tab_label(tab))
        self.scantabs_notebook.set_tab_reorderable(tab.page, True)
        self.scantabs_notebook.set_current_page(num)
        self.update_close_buttons()

    def build_tab_label(self, tab):
        tab.label = Gtk.Label()
        tab.close_button = Gtk.Button.new_from_icon_name('window-close', Gtk.IconSize.MENU)
        tab.close_button.set_relief(Gtk.ReliefStyle.NONE)
        tab.close_button.set_can_focus(False)
        tab.close_button.set_tooltip_text(_('Close tab'))
        tab.close_button.connect('clicked', lambda button: self.close_tab(tab))

        box = Gtk.Box(spacing=2)
        box.pack_start(tab.label, True, True, 0)
        box.pack_start(tab.close_button, False, False, 0)

        eventbox = Gtk.EventBox()
        eventbox.set_visible_window(False)
        eventbox.add(box)
        eventbox.connect('button-press-event', self.scantab_button_press_event_cb, tab)
        eventbox.connect('button-release-event', self.scantab_button_release_event_cb, tab)
        eventbox.show_all()

        self.set_tab_name(tab, tab.name)
        return eventbox

    def set_tab_name(self, tab, name):
        tab.name = name
        tab.label.set_text(name)
        tab.label.set_tooltip_text(name)
        # A notebook gives its tabs their minimum size, which is almost nothing
        # for a label that can be ellipsized. So only do this to long names.
        if len(name) > TAB_NAME_MAX_CHARS:
            tab.label.set_ellipsize(gi.repository.Pango.EllipsizeMode.END)
            tab.label.set_width_chars(TAB_NAME_MAX_CHARS)
        else:
            tab.label.set_ellipsize(gi.repository.Pango.EllipsizeMode.NONE)
            tab.label.set_width_chars(-1)

    # the last tab cannot be closed
    def update_close_buttons(self):
        closable = len(self.scan_tabs) > 1
        for tab in self.scan_tabs.values():
            tab.close_button.set_sensitive(closable)
        self.scantab_popup.get_children()[-1].set_sensitive(closable)

    def rename_tab(self, tab):
        dialog = Gtk.Dialog(title=_('Rename tab'), transient_for=self.main_window, modal=True)
        dialog.add_button(_('_Cancel'), Gtk.ResponseType.CANCEL)
        dialog.add_button(_('_OK'), Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)

        entry = Gtk.Entry(text=tab.name, activates_default=True, hexpand=True)
        box = Gtk.Box(spacing=5, border_width=10)
        box.pack_start(Gtk.Label(label=_('Tab name:')), False, False, 0)
        box.pack_start(entry, True, True, 0)
        box.show_all()
        dialog.get_content_area().add(box)
        entry.grab_focus() # this selects the text

        response = dialog.run()
        name = entry.get_text().strip()
        dialog.destroy()
        if response == Gtk.ResponseType.OK and name:
            self.set_tab_name(tab, name)

    def close_tab(self, tab):
        if len(self.scan_tabs) <= 1:
            return
        if not tab.is_first_scan:
            dialog = Gtk.MessageDialog(transient_for=self.main_window,
                                       modal=True,
                                       message_type=Gtk.MessageType.QUESTION,
                                       buttons=Gtk.ButtonsType.NONE,
                                       text=_('Close "%s"? Its matches will be lost.') % (tab.name,))
            dialog.add_button(_('_Cancel'), Gtk.ResponseType.CANCEL)
            dialog.add_button(_('_Close'), Gtk.ResponseType.OK)
            dialog.set_default_response(Gtk.ResponseType.OK)
            response = dialog.run()
            dialog.destroy()
            if response != Gtk.ResponseType.OK:
                return

        # if this is the current tab, removing its page switches to another one,
        # and only then its session can be freed
        self.scantabs_notebook.remove_page(self.scantabs_notebook.page_num(tab.page))
        del self.scan_tabs[tab.page]
        with self.command_lock:
            self.backend.free_session(tab.session)
        self.update_close_buttons()

    # Swap the contents of the shared scan widgets.
    # Only for the switch-page signal, use the notebook to change the tab.
    def switch_to_tab(self, tab):
        old_tab = self.current_tab
        if tab is old_tab:
            return
        if old_tab is not None:
            old_tab.search_text = self.value_input.get_text()
            old_tab.search_text2 = self.value2_input.get_text()
            old_tab.scan_type = self.scan_type_combobox.get_active_id()
            old_tab.data_type = self.scan_data_type_combobox.get_active_text()
            old_tab.search_scope = self.search_scope_scale.get_value()
            old_tab.scan_range = [entry.get_text() for entry in self.scan_range_inputs]

        with self.command_lock:
            self.backend.select_session(tab.session)
        self.current_tab = tab

        self.scanresult_tv.set_model(tab.liststore)
        self.value_input.set_text(tab.search_text)
        self.value2_input.set_text(tab.search_text2)
        misc.combobox_set_active_item(self.scan_data_type_combobox, tab.data_type)
        self.search_scope_scale.set_value(tab.search_scope)
        for entry, text in zip(self.scan_range_inputs, tab.scan_range):
            entry.set_text(text)
        self.update_found_count()
        self.update_previous_values()
        self.update_scan_state()
        self.update_scan_types(tab.scan_type)
        self.focus_value_input()

    # reset all tabs but the current one
    def reset_other_tabs(self):
        with self.command_lock:
            for tab in self.scan_tabs.values():
                if tab is not self.current_tab:
                    self.backend.select_session(tab.session)
                    self.backend.send_command('reset')
                    tab.liststore.clear()
                    tab.is_first_scan = True
            self.backend.select_session(self.current_tab.session)

    # return None if unknown
    def get_pointer_width(self):
        bits = platform.architecture()[0]
        if not bits.endswith('bit'):
            return None
        try:
            bitn = int(bits[:-len('bit')])
            if bitn not in {8,16,32,64}:
                return None
            else:
                return bitn
        except:
            return None
        
    # return the size in bytes of the value in memory
    def get_type_size(self, typename, value):
        if typename in TYPESIZES: # int or float type; fixed length
            return TYPESIZES[typename]
        elif typename == 'bytearray':
            return (len(value.strip())+1)/3
        elif typename == 'string':
            return len(misc.encode(value))
        return None

    # parse bytes dumped by scanmem into number, string, etc.
    def bytes2value(self, typename, databytes):
        if databytes is None:
            return None
        if typename in TYPENAMES_G2STRUCT:
            return struct.unpack(TYPENAMES_G2STRUCT[typename], databytes)[0]
        elif typename == 'string':
            return misc.decode(databytes, 'replace')
        elif typename == 'bytearray':
            databytes = misc.str2bytes(databytes)
            return ' '.join(['%02x' %(i,) for i in databytes])
        else:
            return databytes

    # return the hexadecimal notation of the text `value`, or '' if it is not valid for the type
    # Numbers have all digits of their size and the most significant one first. Floats are
    # shown as the bits in memory. Strings are shown as bytes, in the order of the memory.
    def value2hex(self, typename, value):
        try:
            if typename == 'bytearray':
                return value
            elif typename == 'string':
                return ' '.join('%02x' % (i,) for i in misc.encode(value))
            elif typename.startswith('float'):
                return struct.pack('>' + TYPENAMES_G2STRUCT[typename], float(value)).hex()
            size = TYPESIZES[typename]
            return '%0*x' % (2 * size, int(value) & ((1 << 8 * size) - 1))
        except (KeyError, ValueError, OverflowError):
            return ''

    # the reverse of value2hex, `old_value` has the size for types without a fixed one
    # raise ValueError if `text` is not hexadecimal or does not fit
    def hex2value(self, typename, text, old_value):
        size = int(self.get_type_size(typename, old_value))
        if typename in TYPESIZES:
            try:
                data = misc.parse_hex(text).to_bytes(size, sys.byteorder)
            except OverflowError:
                raise ValueError(_('%s is too bulky for %s') % (text.strip(), typename))
        else:
            try:
                data = bytes.fromhex(text)
                # a string is written as text, which must be valid and cannot have null characters
                if typename == 'string' and '\0' in misc.decode(data):
                    raise ValueError
            except ValueError:
                raise ValueError(_('Bad value: %s') % (text,))
            if len(data) != size:
                raise ValueError(_('Number of bytes that must be entered: %d') % (size,))
        return str(self.bytes2value(typename, data))

    def scan_for_addr(self, addr):
        bits = self.get_pointer_width()
        if bits is None:
            self.show_error(_('Unknown architecture, you may report to developers'))
            return
        self.reset_scan()
        self.value_input.set_text('%#x'%(addr,))
        misc.combobox_set_active_item(self.scan_data_type_combobox, 'int%d'%(bits,))
        self.scan_type_combobox.set_active_id('exact')
        self.do_scan()

    # show a value in the memory editor, and highlight it to make it easy to find again
    def browse_value(self, addr, typestr, value):
        if not self.browse_memory(addr):
            return
        typestr = self.get_memory_type(typestr)
        length = max(1, int(self.get_type_size(typestr, value)))
        self.memoryeditor_hexview.set_origin(addr, length)
        self.set_memoryeditor_add_type(typestr, length)

    # return False if this is not possible
    def browse_memory(self, addr=None):
        # select a region contains addr
        try:
            self.read_maps()
        except:
            self.show_error(_('Cannot retrieve memory maps of that process, maybe it has '
                              'exited (crashed), or you don\'t have enough privileges'))
            return False
        selected_region = None
        if addr is not None:
            for m in self.maps:
                if m['start_addr'] <= addr and addr < m['end_addr']:
                    selected_region = m
                    break
            if selected_region:
                if selected_region['flags'][0] != 'r': # not readable
                    self.show_error(_('Address %x is not readable') % (addr,))
                    return False
            else:
                self.show_error(_('Address %x is not valid') % (addr,))
                return False
        else:
            # just select the first readable region
            for m in self.maps:
                if m['flags'][0] == 'r':
                    selected_region = m
                    break
            if selected_region is None:
                self.show_error(_('Cannot find a readable region'))
                return False
            addr = selected_region['start_addr']

        if self.read_memory(addr, 1) is None:
            self.show_error(_('Cannot read memory'))
            return False
        start_addr, end_addr, flags = [selected_region[i] for i in ('start_addr', 'end_addr', 'flags')]
        self.memoryeditor_region_label.set_text('%X-%X  %s  %s  %s' % (
            start_addr, end_addr, flags,
            GLib.format_size_full(selected_region['size'], GLib.FormatSizeFlags.IEC_UNITS),
            selected_region['pathname'].rstrip('\n')))
        self.memoryeditor_hexview.set_region(start_addr, end_addr, flags[1] == 'w')
        self.memoryeditor_hexview.go_to(addr)

        # the table of opcodes only follows if there is code at the address
        modules = disasm.ModuleMap(self.maps, self.pid)
        if 'x' in flags:
            self.memoryeditor_codeview.show_address(modules, start_addr, end_addr, addr)
        elif self.memoryeditor_codeview.region is None:
            code_region = self.find_code_region(modules)
            if code_region is not None:
                self.memoryeditor_codeview.show_address(modules, code_region['start_addr'],
                                                        code_region['end_addr'], code_region['start_addr'])

        self.memoryeditor_address_selected_cb(self.memoryeditor_hexview, addr)
        self.memoryeditor_window.present()
        self.memoryeditor_hexview.body.grab_focus()
        return True

    # return the first region with code of the program, or of anything else if there is none
    def find_code_region(self, modules):
        code_regions = [m for m in self.maps if m['flags'][0] == 'r' and m['flags'][2] == 'x']
        for m in code_regions:
            if modules.main is not None and modules.find(m['start_addr']) is modules.main:
                return m
        return code_regions[0] if code_regions else None

    # the views must not wait for a scan, they are refreshed after it
    def read_editor_memory(self, addr, length):
        if self.pid == 0 or self.is_scanning or length <= 0:
            return None
        return self.read_memory(addr, length)

    def write_editor_memory(self, addr, data):
        self.write_value(addr, 'bytearray', ' '.join('%02x' % (i,) for i in data))

    def refresh_memoryeditor(self):
        self.memoryeditor_codeview.refresh()
        self.memoryeditor_hexview.refresh() # this also updates the values in the footer

    # show the memory at the selected address as each data type
    def update_memoryeditor_values(self, *args):
        addr = self.memoryeditor_address
        if addr is None:
            self.memoryeditor_values_label.set_text('')
            return
        texts = []
        for typestr in ('int8', 'int16', 'int32', 'int64', 'float32', 'float64'):
            data = self.memoryeditor_hexview.get_bytes(addr, TYPESIZES[typestr])
            value = self.bytes2value(typestr, data)
            if value is None:
                value = '??'
            elif typestr.startswith('float'):
                value = '%.6g' % (value,)
            texts.append('%s: %s' % (typestr, value))
        self.memoryeditor_values_label.set_text('%X:  %s' % (addr, '  '.join(texts)))

    # `length` is only used by types without a fixed size
    def set_memoryeditor_add_type(self, typestr, length=None):
        self.memoryeditor_add_signed_checkbutton.set_active(not typestr.startswith('uint'))
        misc.combobox_set_active_item(self.memoryeditor_add_type_combobox, typestr.replace('uint', 'int'))
        self.MemoryEditor_AddType_changed_cb(self.memoryeditor_add_type_combobox)
        if length is not None and typestr not in TYPESIZES:
            self.memoryeditor_add_length_spinbutton.set_value(length)

    # runs on the main loop via GLib.timeout_add. get_scan_progress reads the
    # progress value straight over ctypes, not the command pipe, so it is safe
    # to call while a scan runs on the worker thread.
    def progress_watcher(self):
        self.scanprogress_progressbar.set_fraction(self.backend.get_scan_progress())
        return True

    # add what the user entered, return False if the address is invalid
    def add_address_to_cheat_list(self, addr, typestr, length, description):
        try:
            addr = int(addr, 16)
            addr = GObject.Value(GObject.TYPE_UINT64, addr)
        except (ValueError, OverflowError):
            self.show_error(_('Please enter a valid address.'))
            return False

        if not description: description = _('No Description')

        if 'int' in typestr: value = 0
        elif 'float' in typestr: value = 0.0
        elif typestr == 'string': value = ' ' * length
        elif typestr == 'bytearray': value = '00 ' * length
        else: value = None

        self.add_to_cheat_list(addr, value, typestr, description)
        return True

    # determine longest possible type of a scan result
    def get_memory_type(self, typestr):
        for t in typestr.split():
            if t in TYPENAMES_S2G:
                return TYPENAMES_S2G[t]
        return typestr

    def add_to_cheat_list(self, addr, value, typestr, description=_('No Description'), at_end=False):
        vt = self.get_memory_type(typestr)
        if at_end:
            self.cheatlist_liststore.append([False, description, addr, vt, str(value), True])
        else:
            self.cheatlist_liststore.prepend([False, description, addr, vt, str(value), True])

    def init_processlist_treeview(self, treeview, only_apps):
        model = self.processlist_liststore.filter_new(root=None)
        model.set_visible_func(self.processlist_filter_func, only_apps)
        treeview.set_model(Gtk.TreeModelSort(model=model))

        misc.treeview_append_column(treeview, _('Process'), 2
                                        ,attributes = (('text',2),)
                                        ,properties = (('ellipsize', Pango.EllipsizeMode.END),)
                                   )
        column = treeview.get_column(0)
        column.set_expand(True)
        icon_renderer = Gtk.CellRendererPixbuf()
        column.pack_start(icon_renderer, False)
        column.reorder(icon_renderer, 0)
        column.add_attribute(icon_renderer, 'pixbuf', 4)
        column.set_spacing(4)

        misc.treeview_append_column(treeview, 'PID', 0
                                        ,attributes = (('text',0),)
                                   )
        misc.treeview_append_column(treeview, _('User'), 1
                                        ,attributes = (('text',1),)
                                   )
        treeview.set_search_column(2)

    # Show the current processes. Rows that stay are not replaced, to keep the
    # selection and the scroll position.
    def update_processlist(self, processes):
        rows = [(p.pid, p.user, p.get_name(), p.cmdline, self.process_icons.get_icon(p), p.is_app)
                for p in processes.update()]
        empty_lists = [tv for tv in (self.applicationlist_tv, self.processlist_tv) if not len(tv.get_model())]

        store = self.processlist_liststore
        old_rows = self.processlist_rows
        pids = {row[0] for row in rows}
        for i in reversed(range(len(old_rows))):
            if old_rows[i][0] not in pids:
                store.remove(store.get_iter(i))
                del old_rows[i]
        # both are sorted by PID, and the old rows are all in the new ones
        for (i, row) in enumerate(rows):
            if i >= len(old_rows) or old_rows[i][0] != row[0]:
                store.insert(i, row)
                old_rows.insert(i, row)
            elif old_rows[i] != row:
                store[i] = row
        self.processlist_rows = rows

        # e.g. the filter has the name of a game that was just started
        for tv in empty_lists:
            if len(tv.get_model()):
                tv.set_cursor(0)
        return True # keep the timer

    # the process list in the visible tab of the dialog
    def get_current_processlist(self):
        page = self.processlist_notebook.get_nth_page(self.processlist_notebook.get_current_page())
        return page.get_child()

    # return False if no process is selected in `treeview`
    def select_process_of_list(self, treeview):
        (model, iter) = treeview.get_selection().get_selected()
        if iter is None:
            return False
        (pid, command) = model.get(iter, 0, 3)
        self.select_process(pid, command)
        return True

    def select_process(self, pid, process_name):
        # ask backend for attaching the target process
        # update 'current process'
        # reset flags
        # for debug/log
        if self.pid not in (0, pid):
            # an address range of the previous process makes no sense in this one
            self.set_scan_range(*DEFAULT_SCAN_RANGE)
            for tab in self.scan_tabs.values():
                tab.scan_range = [entry.get_text() for entry in self.scan_range_inputs]
        if self.pid != pid:
            self.unreadable_regions = []
            self.memoryeditor_window.hide()
            self.memoryeditor_address = None
            self.memoryeditor_codeview.clear()
            self.memoryeditor_hexview.clear()
        self.pid = pid
        try:
            self.read_maps()
        except:
            self.pid = 0
            self.process_label.set_text(_('No process selected'))
            self.process_label.set_property('tooltip-text', _('Select a process'))
            self.show_error(_('Cannot retrieve memory maps of that process, maybe it has '
                              'exited (crashed), or you don\'t have enough privileges'))
        else:
            self.process_label.set_text('%d - %s' % (pid, process_name))
            self.process_label.set_property('tooltip-text', process_name)

        with self.command_lock:
            self.backend.send_command('pid %d' % (pid,))
            self.reset_scan()
            # the addresses in the other tabs do not apply to this process either
            self.reset_other_tabs()

        # unlock all entries in cheat list
        for i in range(len(self.cheatlist_liststore)):
            self.cheatlist_liststore[i][0] = False

    def read_maps(self):
        lines = open('/proc/%d/maps' % (self.pid,)).readlines()
        self.maps = []
        for l in lines:
            item = {}
            info = l.split(' ', 5)
            addr = info[0]
            idx = addr.index('-')
            item['start_addr'] = int(addr[:idx],16)
            item['end_addr'] = int(addr[idx+1:],16)
            item['size'] = item['end_addr'] - item['start_addr']
            item['flags'] = info[1]
            item['offset'] = info[2]
            item['dev'] = info[3]
            item['inode'] = int(info[4])
            if len(info) < 6:
                item['pathname'] = ''
            else:
                item['pathname'] = info[5].lstrip() # don't use strip
            self.maps.append(item)

    def reset_scan(self):
        # reset search type and value type
        self.scanresult_liststore.clear()
        
        with self.command_lock:
            self.backend.send_command('reset')
            self.update_scan_result()

        self.update_scan_state()
        self.focus_value_input()

    # go back to the state before the last scan of the current tab
    def undo_scan(self):
        if self.is_scanning:
            return
        with self.command_lock:
            self.backend.undo_scan()
            self.update_scan_result()
        self.update_scan_state()
        self.focus_value_input()

    # make the widgets match the scan state of the current tab
    def update_scan_state(self):
        # this is also False if the first scan was undone or could not be started
        self.is_first_scan = not self.backend.is_scanned()
        self.scanoption_frame.set_sensitive(self.is_first_scan)
        self.scan_data_type_combobox.set_sensitive(self.is_first_scan)
        self.update_scan_types(self.scan_type_combobox.get_active_id())
        self.scanprogress_progressbar.set_fraction(self.backend.get_scan_progress())
        self.update_undo_button()
        self.queue_region_summary_update()

    # list the scan types that are possible now, and select `scan_type` if it is one of them
    def update_scan_types(self, scan_type):
        scan_types = FIRST_SCAN_TYPES if self.is_first_scan else NEXT_SCAN_TYPES
        if self.scan_data_type_combobox.get_active_text() in {'bytearray', 'string'}:
            scan_types = [i for i in scan_types if i in NON_NUMERIC_SCAN_TYPES]

        if scan_types != self.listed_scan_types:
            self.listed_scan_types = scan_types
            self.scan_type_combobox.remove_all()
            for i in scan_types:
                self.scan_type_combobox.append(i, SCAN_TYPES[i][0])
        self.scan_type_combobox.set_active_id(scan_type if scan_type in scan_types else 'exact')
        # a scan may have enabled it without changing the scan type
        self.update_value_input()

    def update_value_input(self):
        syntax = SCAN_TYPES[self.scan_type_combobox.get_active_id()][1]
        value_count = syntax.count('%s')
        self.value_input.set_sensitive(value_count > 0)
        self.value_and_label.set_visible(value_count > 1)
        self.value2_input.set_visible(value_count > 1)

    # if no value is needed, Enter can still be used to scan
    def focus_value_input(self):
        if self.value_input.get_sensitive():
            self.value_input.grab_focus()
        else:
            self.scan_button.grab_focus()

    def update_undo_button(self):
        self.undo_button.set_sensitive(self.backend.get_undo_count() > 0)

    def apply_scan_settings (self):
        # scan data type
        assert(self.scan_data_type_combobox.get_active() >= 0)
        datatype = self.scan_data_type_combobox.get_active_text()

        # Tell the scanresult sort function if a numeric cast is needed
        isnumeric = ('int' in datatype or 'float' in datatype or 'number' in datatype)
        for col in (1, 10):
            self.scanresult_liststore.set_sort_func(col, misc.value_compare, (col, isnumeric))

        with self.command_lock:
            self.backend.send_command('option scan_data_type %s' % (datatype,))
        self.apply_region_settings(*self.get_scan_range())

    # make the backend list the regions of the search scope between two addresses
    # this also clears the matches; only use it before the first scan
    def apply_region_settings(self, start, stop):
        with self.command_lock:
            self.backend.send_command('option region_scan_level %d' % (1 + int(self.search_scope_scale.get_value()),))
            self.backend.send_command('option region_scan_start %x' % (start,))
            self.backend.send_command('option region_scan_stop %x' % (stop,))
            # TODO: ugly; these options only take effect after a reset
            self.backend.send_command('reset')

    def format_address(self, address):
        return '%0*x' % (2 * struct.calcsize('P'), address)

    def set_scan_range(self, start, stop):
        for entry, address in zip(self.scan_range_inputs, (start, stop)):
            entry.set_text(self.format_address(address))

    # return the first and the last address; an empty input stands for its default
    # raise if something is invalid
    def get_scan_range(self):
        start, stop = [misc.parse_address(entry.get_text(), MAX_ADDRESS) if entry.get_text().strip() else default
                       for entry, default in zip(self.scan_range_inputs, DEFAULT_SCAN_RANGE)]
        if start > stop:
            raise ValueError(_('The start address is above the stop address.'))
        return start, stop

    # Several inputs may change at once, and the backend may not be ready yet.
    # So wait until the main loop is idle.
    def queue_region_summary_update(self):
        if self.region_summary_id is None:
            self.region_summary_id = GLib.idle_add(self.update_region_summary)

    # show how much memory the current tab scans
    def update_region_summary(self):
        self.region_summary_id = None
        if self.is_scanning:
            return False # it is updated after the scan

        summary = ''
        if self.pid != 0 and not self.backend.process_is_dead(self.pid):
            try:
                with self.command_lock:
                    # later scans use the regions of the first one
                    if self.is_first_scan:
                        self.apply_region_settings(*self.get_scan_range())
                    sizes = [region[1] for region in self.backend.regions()]
                summary = _('Regions: %s (%s)') % (
                    self.format_count(len(sizes)),
                    GLib.format_size_full(sum(sizes), GLib.FormatSizeFlags.IEC_UNITS))
            except ValueError:
                summary = _('Invalid range')
        self.region_summary_label.set_text(summary)
        return False # one-shot

    # remember which regions the first scan of the current tab could not read
    # The backend forgets this when it lists the regions again.
    def update_unreadable_regions(self):
        with self.command_lock:
            readable, unreadable = self.backend.scanned_regions()
        scanned = sorted(readable + unreadable)
        # this scan is newer, but it may not have reached all regions
        self.unreadable_regions = sorted(
            [region for region in self.unreadable_regions
             if misc.find_overlapping_region(scanned, region) is None] + unreadable)

    # The address range can cut off a part of a scanned region, so do not compare the
    # addresses exactly. With another access or file it is new memory at the same place.
    def is_region_unreadable(self, region):
        found = misc.find_overlapping_region(self.unreadable_regions, region)
        return found is not None and found[3:] == region[3:]

    # let the user set the address range to regions of the current search scope
    def choose_region(self):
        with self.command_lock:
            self.apply_region_settings(*DEFAULT_SCAN_RANGE)
            regions = self.backend.regions()
        # this also goes back to the range that was entered
        self.queue_region_summary_update()

        #                         start,               size,                type, permissions, file, status
        liststore = Gtk.ListStore(GObject.TYPE_UINT64, GObject.TYPE_UINT64, str,  str,         str,  str)
        for region in regions:
            liststore.append(region + (_('Not readable') if self.is_region_unreadable(region) else '',))

        treeview = Gtk.TreeView(model=liststore)
        is_dark = misc.has_dark_theme(self.scanresult_tv)
        warning_color = WARNING_COLOR_ON_DARK if is_dark else WARNING_COLOR_ON_LIGHT

        # show the text of a column, and the whole row in another color if it has a status
        def get_data_func(col, format_value=str):
            def data_func(column, cell, model, iter, data=None):
                cell.set_property('text', format_value(model.get_value(iter, col)))
                # selected rows keep the text color that fits their background
                if model.get_value(iter, 5) and not treeview.get_selection().iter_is_selected(iter):
                    cell.set_property('foreground', warning_color)
                else:
                    cell.set_property('foreground-set', False)
            return data_func

        monospace = (('family', 'monospace'),)
        for title, col, format_value, properties in (
                (_('Address'), 0, lambda address: '%x' % (address,), monospace),
                (_('Size'), 1, lambda size: GLib.format_size_full(size, GLib.FormatSizeFlags.IEC_UNITS),
                 (('xalign', 1),)),
                (_('Type'), 2, str, monospace),
                (_('Access'), 3, str, monospace),
                (_('Status'), 5, str, None),
                (_('File'), 4, str, None)):
            misc.treeview_append_column(treeview, title, col, properties=properties,
                                        data_func=get_data_func(col, format_value))
        treeview.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        # typing searches for a part of the file name; the function returns False for a match
        treeview.set_search_column(4)
        treeview.set_search_equal_func(
            lambda model, column, key, iter: key.lower() not in model.get_value(iter, column).lower())

        dialog = Gtk.Dialog(title=_('Choose region'), transient_for=self.main_window, modal=True)
        dialog.set_default_size(650, 450)
        dialog.add_button(_('_Cancel'), Gtk.ResponseType.CANCEL)
        dialog.add_button(_('_OK'), Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        treeview.connect('row-activated', lambda *args: dialog.response(Gtk.ResponseType.OK))

        scrolledwindow = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        scrolledwindow.add(treeview)
        hint = Gtk.Label(label=_('These are the regions of the current search scope. If you select several of them, '
                                 'the range goes from the first one to the last one.'),
                         wrap=True, xalign=0, max_width_chars=60)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, border_width=5)
        box.pack_start(hint, False, False, 0)
        box.pack_start(scrolledwindow, True, True, 0)
        box.show_all()
        dialog.get_content_area().pack_start(box, True, True, 0)
        treeview.grab_focus()

        response = dialog.run()
        rows = [liststore[path] for path in treeview.get_selection().get_selected_rows()[1]]
        dialog.destroy()
        if response == Gtk.ResponseType.OK and rows:
            self.set_scan_range(min(row[0] for row in rows), max(row[0] + row[1] - 1 for row in rows))

    # perform scanning through backend
    # set GUI if needed
    def do_scan(self):
        if self.pid == 0:
            self.show_error(_('Please select a process'))
            return
        assert(self.scan_data_type_combobox.get_active() >= 0)
        data_type = self.scan_data_type_combobox.get_active_text()
        scan_type = self.scan_type_combobox.get_active_id()

        try:
            cmd = misc.get_scan_command(scan_type, SCAN_TYPES[scan_type][1], data_type,
                                        self.value_input.get_text(), self.value2_input.get_text(),
                                        self.is_first_scan)
        except Exception as e:
            # this is not quite good
            self.show_error(e.args[0])
            return

        # set scan options only when first scan, since this will reset backend
        if self.is_first_scan:
            try:
                self.apply_scan_settings()
            except ValueError as e:
                self.show_error(e.args[0])
                return
            if not self.backend.regions():
                self.show_error(_('There is no memory to scan. Check the search scope, the address range, '
                                  'and whether the process is still running.'))
                return

        # disable the window before perform scanning, such that if result come so fast, we won't mess it up
        self.scanoption_frame.set_sensitive(False)

        # disable set of widgets interfering with the scan
        for wid in self.disablelist:
            wid.set_sensitive(False)
        self.undo_button.set_sensitive(False)
        
        # Replace scan_button with stop_button
        self.scan_button.set_visible(False)
        self.stop_button.set_visible(True)

        self.is_scanning = True
        was_first_scan = self.is_first_scan
        self.is_first_scan = False
        self.progress_watcher_id = GLib.timeout_add(PROGRESS_INTERVAL,
            self.progress_watcher, priority=GLib.PRIORITY_DEFAULT_IDLE)
        threading.Thread(target=self.scan_thread_func, args=(cmd, was_first_scan)).start()

    # the worker thread only does the blocking backend call, then hands the
    # widget updates back to the main loop with idle_add. touching GTK widgets
    # off the main thread is not safe.
    def scan_thread_func(self, cmd, was_first_scan):
        with self.command_lock:
            self.backend.send_command(cmd)
        GLib.idle_add(self._on_scan_finished, was_first_scan)

    # runs on the main loop
    def _on_scan_finished(self, was_first_scan):
        GLib.source_remove(self.progress_watcher_id)

        # enable set of widgets interfering with the scan
        for wid in self.disablelist:
            wid.set_sensitive(True)

        # Replace stop_button with scan_button
        self.stop_button.set_visible(False)
        self.scan_button.set_visible(True)

        self.is_scanning = False
        if was_first_scan: # later scans only read the matches
            self.update_unreadable_regions()
        self.update_scan_result()
        self.update_scan_state()
        self.focus_value_input()

        return False  # one-shot

    # format a non-negative integer with the digit grouping of the user's locale
    def format_count(self, number):
        return misc.group_digits(number, NUMBER_FORMAT['thousands_sep'], NUMBER_FORMAT['grouping'])

    def update_found_count(self):
        match_count = self.backend.get_match_count()
        self.found_count_label.set_text(_('Found: %s') % (
            self.format_count(match_count),))
        return match_count

    # show the result columns of the setting in its order, after the address and the value
    def arrange_result_columns(self):
        previous = self.scanresult_tv.get_column(1)
        for name in SETTINGS['result_columns']:
            self.scanresult_tv.move_column_after(self.result_columns[name], previous)
            previous = self.result_columns[name]
        for name, column in self.result_columns.items():
            column.set_visible(name in SETTINGS['result_columns'])

    # fill the column 'previous' if it was not shown yet when the matches were listed
    def update_previous_values(self):
        # the end of a scan lists the matches anyway
        if ('previous' in SETTINGS['result_columns'] and not self.current_tab.has_previous_values
                and len(self.scanresult_liststore) and not self.is_scanning
                and not self.backend.process_is_dead(self.pid)):
            self.update_scan_result()

    # return the texts of the column 'previous' for all `matches`
    def get_previous_values(self, matches):
        types = [TYPENAMES_S2G[t.split(' ', 1)[0]] for (mid, addr, off, rt, val, t) in matches]
        locations = [(int(match[1], 16), int(self.get_type_size(typestr, match[4])))
                     for match, typestr in zip(matches, types)]
        return ['' if data is None else str(self.bytes2value(typestr, data))
                for data, typestr in zip(self.backend.read_scanned_values(locations), types)]

    def update_scan_result(self):
        match_count = self.update_found_count()
        if (match_count > SCAN_RESULT_LIST_LIMIT) or (self.backend.process_is_dead(self.pid)):
            self.scanresult_liststore.clear()
        else:
            with self.command_lock:
                matches = [match for match in self.backend.matches() if match[5] != 'unknown']
                has_previous_values = 'previous' in SETTINGS['result_columns']
                previous_values = self.get_previous_values(matches) if has_previous_values else [''] * len(matches)
            self.current_tab.has_previous_values = has_previous_values

            self.scanresult_tv.set_model(None)
            # temporarily disable model for scanresult_liststore for the sake of performance
            self.scanresult_liststore.clear()
            addr = GObject.Value(GObject.TYPE_UINT64)
            off = GObject.Value(GObject.TYPE_UINT64)
            for (mid_str, addr_str, off_str, rt, val, t), previous in zip(matches, previous_values):
                mid = int(mid_str)
                # `insert_with_valuesv` has the same function of `append`, but it's 7x faster
                # python3 has problems with int's, so we need a forced guint64 conversion
                # See: https://bugzilla.gnome.org/show_bug.cgi?id=769532
                # Still 5x faster even with the extra baggage
                addr.set_uint64(int(addr_str, 16))
                off.set_uint64(int(off_str, 16))
                self.scanresult_liststore.insert_with_valuesv(-1, [0, 1, 2, 3, 4, 5, 6, 7, 10],
                                                             [addr, val, t, True, off, rt, mid, val, previous])
                # self.scanresult_liststore.append([addr, val, t, True, off, rt, mid, val, None, False, previous])
            self.scanresult_tv.set_model(self.scanresult_liststore)

    # return range(r1, r2) where all rows between r1 and r2 (EXCLUSIVE) are visible
    # return range(0, 0) if no row visible
    def get_visible_rows(self, treeview):
        _range = treeview.get_visible_range()
        try:
            r1 = _range[0][0]
            r2 = _range[1][0] + 1
        except:
            r1 = r2 = 0
        return range(r1, r2)

    # read/write data periodically
    def data_worker(self):
        if (self.is_scanning) or (self.pid == 0) or (self.backend.process_is_dead(self.pid)):
            return not self.exit_flag
        if self.command_lock.acquire(0): # non-blocking
            try:
                # Write to memory locked values in cheat list
                for i in self.cheatlist_liststore:
                    if i[0] and i[5]: # locked and valid
                        self.write_value(i[2], i[3], i[4]) # addr, typestr, value
                # Update visible (and unlocked) cheat list rows
                rows = self.get_visible_rows(self.cheatlist_tv)
                for i in rows:
                    locked, desc, addr, typestr, value, valid = self.cheatlist_liststore[i]
                    if valid and not locked:
                        newvalue = self.read_value(addr, typestr, value)
                        if newvalue is None:
                            self.cheatlist_liststore[i] = (False, desc, addr, typestr, '??', False)
                        elif newvalue != value and not self.cheatlist_editing:
                            self.cheatlist_liststore[i] = (locked, desc, addr, typestr, str(newvalue), valid)
                # Update visible scanresult rows
                rows = self.get_visible_rows(self.scanresult_tv)
                for i in rows:
                    row = self.scanresult_liststore[i]
                    addr, cur_value, scanmem_type, valid = row[:4]
                    if valid:
                        scan_value, unchanged_value = row[7], row[8]
                        typestr = TYPENAMES_S2G[scanmem_type.split(' ', 1)[0]]
                        # the size is taken from the scanned value, the one of a decoded string may differ
                        data = self.read_memory(addr, self.get_type_size(typestr, scan_value))
                        if data is not None:
                            new_value = str(self.bytes2value(typestr, data))
                            if unchanged_value is None and misc.is_listed_value(typestr, data, scan_value):
                                # from now on compare live values, they have the full precision
                                row[8] = unchanged_value = new_value
                            row[9] = new_value != unchanged_value
                            row[1] = new_value
                        else:
                            row[9] = False
                            row[1] = '??'
                            row[3] = False
                if self.memoryeditor_window.get_visible():
                    self.refresh_memoryeditor()
            finally:
                self.command_lock.release()
        return not self.exit_flag

    def read_value(self, addr, typestr, prev_value):
        return self.bytes2value(typestr, self.read_memory(addr, self.get_type_size(typestr, prev_value)))
    
    # addr could be int or str
    def read_memory(self, addr, length):
        if not isinstance(addr,str):
            addr = '%x'%(addr,)

        with self.command_lock:
            data = self.backend.send_command('dump %s %d' %(addr, length), get_output=True)

        # TODO raise Exception here isn't good
        if len(data) != length:
            # self.show_error('Cannot access target memory')
            data = None
        return data
            
    # addr could be int or str
    def write_value(self, addr, typestr, value):
        if not isinstance(addr,str):
            addr = '%x'%(addr,)
        # scanmem writes signed and unsigned integers with the same type
        typestr = typestr.replace('uint', 'int')

        with self.command_lock:
            self.backend.send_command('write %s %s %s'%(typestr, addr, value))

    def exit(self, object, data=None):
        self.exit_flag = True
        self.backend.exit_cleanup()
        Gtk.main_quit()

    def check_backend_version(self):
        if self.backend.version != VERSION:
            self.show_error(_('Version of scanmem mismatched, you may encounter problems. Please make sure you are using the same version of GameConqueror as scanmem.'))


if __name__ == '__main__':
    # Parse cmdline arguments
    parser = argparse.ArgumentParser(prog='GameConqueror',
                                     description=_("A GUI for scanmem, a game hacking tool"),
                                     epilog=_('Report bugs to ') + PACKAGE_BUGREPORT + '.')
    parser.add_argument('-s', '--search', metavar='val', dest='search_value',
                        help=_('prefill the search box'))
    parser.add_argument('-v', '--version', action='version', version='%(prog)s ' + VERSION)
    parser.add_argument("pid", nargs='?', type=int, help=_("PID of the process"))
    args = parser.parse_args()

    # Init application
    gc_instance = GameConqueror()

    # Attach to given pid (if any)
    if (args.pid is not None) :
        process_name = processlist.read_cmdline(args.pid)
        gc_instance.select_process(args.pid, process_name)

    # Prefill the search box (if asked)
    if (args.search_value is not None) :
        gc_instance.input_box.set_text(args.search_value)

    # Start
    Gtk.main()
