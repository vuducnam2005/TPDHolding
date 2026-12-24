import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";

/**
 * MOBILE-UI-002 — wide tables become labelled cards on phones.
 *
 * The cards are pure CSS (mobile_table_cards.scss). CSS cannot read a column title, so while the
 * screen is small this service copies each title to `data-label` on the cells below it and marks
 * the table with `data-tp-cards`. At 768px and wider the observer is off and the marks are gone:
 * desktop tables are never touched.
 */
const TABLES = [
    ".o_list_view .o_list_table",
    ".tp_req_table:not(.tp_req_diff_table):not(.tp_req_list_table)",
    ".tp-ops-table",
    ".tp-gov-table",
    ".tp-do-table",
    ".o_tp_eq_data_table",
    ".o_tp_att_ov_recent_table",
    ".o_tp_att_ov_table",
    ".o_tp_face_table",
].join(",");
const FILLED = "img, svg, input, select, textarea, button, a, i.oi";
// Search boxes built as plain text inputs: ask the phone for its search keyboard. No effect on a PC.
const SEARCH = 'input[type="text"][placeholder^="Tìm"]:not([inputmode]), .o_searchview_input:not([inputmode])';
const MIN_COLUMNS = 3; // two columns already read well as label / value

function labelTable(table) {
    const head = table.tHead?.rows;
    if (head?.length !== 1 || head[0].cells.length < MIN_COLUMNS) {
        return;
    }
    const labels = [];
    for (const cell of head[0].cells) {
        labels.push(cell.textContent.trim(), ...Array(cell.colSpan - 1).fill(""));
    }
    for (const body of table.tBodies) {
        for (const row of body.rows) {
            let index = 0;
            for (const cell of row.cells) {
                const label = cell.colSpan === 1 ? labels[index] : "";
                if ((cell.dataset.label || "") !== label) {
                    cell.dataset.label = label;
                }
                index += cell.colSpan;
                const empty = !cell.textContent.trim() && !cell.querySelector(FILLED);
                if (("empty" in cell.dataset) !== empty) {
                    empty ? (cell.dataset.empty = "") : delete cell.dataset.empty;
                }
            }
        }
    }
    table.dataset.tpCards = "1";
}

export const mobileTableCardsService = {
    dependencies: ["ui"],
    start(env, { ui }) {
        let frame = 0;
        const run = () => {
            frame = 0;
            document.querySelectorAll(TABLES).forEach(labelTable);
            for (const input of document.querySelectorAll(SEARCH)) {
                input.inputMode = "search";
            }
        };
        const observer = new MutationObserver(() => {
            frame ||= browser.requestAnimationFrame(run);
        });
        let active = false;
        const sync = () => {
            if (ui.isSmall === active) {
                return;
            }
            active = ui.isSmall;
            if (active) {
                observer.observe(document.body, { childList: true, characterData: true, subtree: true });
                run();
                return;
            }
            observer.disconnect();
            browser.cancelAnimationFrame(frame);
            frame = 0;
            for (const table of document.querySelectorAll("table[data-tp-cards]")) {
                delete table.dataset.tpCards;
                for (const cell of table.querySelectorAll("[data-label]")) {
                    delete cell.dataset.label;
                    delete cell.dataset.empty;
                }
            }
        };
        ui.bus.addEventListener("resize", sync);
        sync();
    },
};

registry.category("services").add("tp_mobile_table_cards", mobileTableCardsService);
