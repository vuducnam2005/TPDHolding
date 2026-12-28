/** @odoo-module */
/** Safe structured Markdown parser (AST nodes rendered via OWL t-out; never HTML injection / t-raw). */

function parseInlineSpans(line) {
    const spans = [];
    const pattern = /(\*\*[^*\n]+\*\*|\*[^*\n]+\*|_[^_\n]+_|`[^`\n]+`)/g;
    let lastIndex = 0;
    let match;
    while ((match = pattern.exec(line)) !== null) {
        if (match.index > lastIndex) {
            spans.push({ kind: "text", text: line.slice(lastIndex, match.index) });
        }
        const token = match[0];
        if (token.startsWith("**") && token.endsWith("**")) {
            spans.push({ kind: "bold", text: token.slice(2, -2) });
        } else if (token.startsWith("*") && token.endsWith("*")) {
            spans.push({ kind: "italic", text: token.slice(1, -1) });
        } else if (token.startsWith("_") && token.endsWith("_")) {
            spans.push({ kind: "italic", text: token.slice(1, -1) });
        } else if (token.startsWith("`") && token.endsWith("`")) {
            spans.push({ kind: "code", text: token.slice(1, -1) });
        }
        lastIndex = pattern.lastIndex;
    }
    if (lastIndex < line.length) {
        spans.push({ kind: "text", text: line.slice(lastIndex) });
    }
    return spans.length ? spans : [{ kind: "text", text: "" }];
}

function splitTableRow(line) {
    let raw = String(line || "").trim();
    if (raw.startsWith("|")) {
        raw = raw.slice(1);
    }
    if (raw.endsWith("|")) {
        raw = raw.slice(0, -1);
    }
    return raw.split("|").map((cell) => cell.trim());
}

function isTableSeparator(line) {
    const cells = splitTableRow(line);
    if (!cells.length) {
        return false;
    }
    return cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function looksLikeTableRow(line) {
    const trimmed = String(line || "").trim();
    return trimmed.startsWith("|") && trimmed.includes("|", 1);
}

export function parseSafeMarkdownBlocks(rawText) {
    const text = String(rawText || "").replace(/\r\n/g, "\n").trim();
    if (!text) {
        return [];
    }
    const lines = text.split("\n");
    const blocks = [];
    let listItems = null;

    const flushList = () => {
        if (listItems && listItems.length) {
            blocks.push({ kind: "list", items: listItems });
        }
        listItems = null;
    };

    for (let i = 0; i < lines.length; i++) {
        const line = lines[i].trimEnd();
        const trimmed = line.trim();
        if (!trimmed) {
            flushList();
            continue;
        }
        if (looksLikeTableRow(trimmed) && i + 1 < lines.length && isTableSeparator(lines[i + 1].trim())) {
            flushList();
            const headers = splitTableRow(trimmed).map((h) => parseInlineSpans(h));
            const rows = [];
            i += 2;
            while (i < lines.length && looksLikeTableRow(lines[i].trim())) {
                const rawCells = splitTableRow(lines[i].trim());
                const normalized = headers.map((_, colIdx) => parseInlineSpans(rawCells[colIdx] ?? ""));
                rows.push(normalized);
                i++;
            }
            i--;
            const nextTable = { kind: "table", headers, rows };
            const prevBlock = blocks[blocks.length - 1];
            if (!prevBlock || prevBlock.kind !== "table" || JSON.stringify(prevBlock) !== JSON.stringify(nextTable)) {
                blocks.push(nextTable);
            }
            continue;
        }
        if (/^#{1,4}\s+/.test(trimmed)) {
            flushList();
            blocks.push({
                kind: "heading",
                spans: parseInlineSpans(trimmed.replace(/^#{1,4}\s+/, "")),
            });
            continue;
        }
        if (/^>\s+/.test(trimmed)) {
            flushList();
            blocks.push({
                kind: "quote",
                spans: parseInlineSpans(trimmed.replace(/^>\s+/, "")),
            });
            continue;
        }
        const bulletMatch = trimmed.match(/^(?:[-*•]|\d+\.)\s+(.*)$/);
        if (bulletMatch) {
            if (!listItems) {
                listItems = [];
            }
            const indent = /^\s{2,}[-*•]/.test(line);
            listItems.push({ indent, spans: parseInlineSpans(bulletMatch[1]) });
            continue;
        }
        flushList();
        blocks.push({ kind: "paragraph", spans: parseInlineSpans(trimmed) });
    }
    flushList();
    return blocks;
}
