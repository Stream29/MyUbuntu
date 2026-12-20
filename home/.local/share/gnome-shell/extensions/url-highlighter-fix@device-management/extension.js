import Pango from 'gi://Pango';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import {URLHighlighter} from 'resource:///org/gnome/shell/ui/messageList.js';

import {createFindUrlAtPos} from './policy.js';

export default class UrlHighlighterFixExtension extends Extension {
    enable() {
        if (this._patchedFn)
            return;

        this._origFindUrlAtPos = URLHighlighter.prototype._findUrlAtPos;
        this._patchedFn = createFindUrlAtPos(Pango.SCALE);
        URLHighlighter.prototype._findUrlAtPos = this._patchedFn;
    }

    disable() {
        if (this._patchedFn && URLHighlighter.prototype._findUrlAtPos === this._patchedFn)
            URLHighlighter.prototype._findUrlAtPos = this._origFindUrlAtPos;

        this._origFindUrlAtPos = null;
        this._patchedFn = null;
    }
}
