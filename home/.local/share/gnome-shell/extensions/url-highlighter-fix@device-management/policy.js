/**
 * Pure hit-testing helpers for patching GNOME Shell's URLHighlighter._findUrlAtPos().
 *
 * GNOME Shell 50's built-in URLHighlighter._findUrlAtPos() iterates every character
 * `0..this.clutter_text.text.length` on every pointer motion event, calling
 * `clutter_text.position_to_coords(i)` (O(N^2) via pango_layout_get_cursor_pos +
 * g_utf8_pointer_to_offset + repeated C->JS string copies).
 *
 * Replacing that scan with Pango.Layout.xy_to_index() + cached UTF-8 byte ranges
 * reduces pointer hit-testing to O(lines + urls) and skips work completely when
 * a notification contains no URLs.
 */

/**
 * Convert UTF-16 URL spans `{pos, url}` against `plainText` into UTF-8 byte ranges
 * `[{id, startByte, endByte}]` in a single linear pass up to the end of the last URL.
 *
 * @param {string} plainText
 * @param {Array<{pos: number, url: string}>} urls
 * @returns {Array<{id: number, startByte: number, endByte: number}>}
 */
export function computeUrlByteRanges(plainText, urls) {
    if (!plainText || !Array.isArray(urls) || urls.length === 0)
        return [];

    const textLen = plainText.length;
    const targets = new Set();
    let maxEnd = 0;

    for (let id = 0; id < urls.length; id++) {
        const item = urls[id];
        if (!item || typeof item.pos !== 'number' || typeof item.url !== 'string')
            continue;
        const start = Math.max(0, Math.min(textLen, item.pos));
        const end = Math.max(start, Math.min(textLen, item.pos + item.url.length));
        if (end <= start)
            continue;
        targets.add(start);
        targets.add(end);
        if (end > maxEnd)
            maxEnd = end;
    }

    if (targets.size === 0)
        return [];

    const utf16ToByte = new Map();
    let byteOffset = 0;
    let i = 0;
    while (i <= maxEnd) {
        if (targets.has(i))
            utf16ToByte.set(i, byteOffset);
        if (i === maxEnd)
            break;

        const code = plainText.charCodeAt(i);
        if (code < 0x80) {
            byteOffset += 1;
            i += 1;
        } else if (code < 0x800) {
            byteOffset += 2;
            i += 1;
        } else if (code >= 0xD800 && code <= 0xDBFF && i + 1 < textLen) {
            const low = plainText.charCodeAt(i + 1);
            if (low >= 0xDC00 && low <= 0xDFFF) {
                byteOffset += 4;
                i += 2;
                // Defensive: if a target landed on the low surrogate, map it cleanly.
                if (targets.has(i - 1))
                    utf16ToByte.set(i - 1, byteOffset);
                continue;
            }
            byteOffset += 3;
            i += 1;
        } else {
            byteOffset += 3;
            i += 1;
        }
    }

    const ranges = [];
    for (let id = 0; id < urls.length; id++) {
        const item = urls[id];
        if (!item || typeof item.pos !== 'number' || typeof item.url !== 'string')
            continue;
        const start = Math.max(0, Math.min(textLen, item.pos));
        const end = Math.max(start, Math.min(textLen, item.pos + item.url.length));
        if (end <= start)
            continue;
        const startByte = utf16ToByte.get(start);
        const endByte = utf16ToByte.get(end);
        if (startByte !== undefined && endByte !== undefined && endByte > startByte)
            ranges.push({id, startByte, endByte});
    }

    return ranges;
}

/**
 * Look up which URL range contains `byteIndex`.
 *
 * @param {Array<{id: number, startByte: number, endByte: number}>} ranges
 * @param {number} byteIndex
 * @returns {number}
 */
export function findUrlIndexAtByte(ranges, byteIndex) {
    if (!ranges || ranges.length === 0 || byteIndex < 0)
        return -1;

    for (let i = 0; i < ranges.length; i++) {
        const r = ranges[i];
        if (byteIndex >= r.startByte && byteIndex < r.endByte)
            return r.id;
    }
    return -1;
}

/**
 * Build the replacement `_findUrlAtPos(x, y)` method bound to a given `Pango.SCALE`.
 *
 * Uses a closure-scoped WeakMap so cached UTF-8 byte ranges are collected
 * automatically when notification actors are destroyed or the extension disables.
 *
 * @param {number} pangoScale
 * @returns {(x: number, y: number) => number}
 */
export function createFindUrlAtPos(pangoScale = 1024) {
    const rangeCache = new WeakMap();

    return function findUrlAtPosFast(stageX, stageY) {
        const urls = this._urls;
        if (!urls || urls.length === 0)
            return -1;

        const clutterText = this.clutter_text;
        if (!clutterText)
            return -1;

        const [ok, localX, localY] = clutterText.transform_stage_point(stageX, stageY);
        if (!ok)
            return -1;

        const layout = clutterText.get_layout();
        if (!layout)
            return -1;

        const [offsetX, offsetY] = clutterText.get_layout_offsets();
        const lx = Math.round((localX - offsetX) * pangoScale);
        const ly = Math.round((localY - offsetY) * pangoScale);
        const [inside, byteIndex] = layout.xy_to_index(lx, ly);
        if (!inside)
            return -1;

        let cached = rangeCache.get(this);
        if (!cached || cached.urlsRef !== urls || cached.textRef !== this._text) {
            const plainText = clutterText.text ?? '';
            cached = {
                urlsRef: urls,
                textRef: this._text,
                ranges: computeUrlByteRanges(plainText, urls),
            };
            rangeCache.set(this, cached);
        }

        return findUrlIndexAtByte(cached.ranges, byteIndex);
    };
}
