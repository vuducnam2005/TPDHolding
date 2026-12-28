import { computed, proxy } from "@odoo/owl";
import { router } from "@web/core/browser/router";
import { registry } from "@web/core/registry";
import { useBus } from "@web/core/utils/hooks";
import { WebClient } from "@web/webclient/webclient";
import {
    LEGACY_NAV_SECTION_MAP,
    NAV_GROUP_BY_KEY,
    NAV_PAGE_TAG,
    groupKeyForGroupedApp,
    indexMenus,
    isGroupedApp,
    isSidebarGroup,
    leafMatchesAction,
    navCrumbParts,
    navRelease,
    resolveGroup,
} from "@tp_web_home/navigation/nav_catalog";
import { isModifiedNavClick, openNavLeaf } from "@tp_web_home/navigation/nav_open";
import { clearNavContext, setNavContext } from "@tp_web_home/navigation/nav_state";
import { fold } from "../prefs";
import {
    navPrefs,
    readNavLastLeaf,
    resetNavPrefs,
    saveNavPrefs,
    writeNavLastLeaf,
} from "../nav_prefs";
import { TpHrPrefs, TpHrSidebar } from "./sidebar";

// At most one filter restore per URL restore (page load, back/forward). The reopen itself
// never fires popstate, so it can not loop.
let leafContextRestored = false;
window.addEventListener("popstate", () => {
    leafContextRestored = false;
});

/** True when every key of the leaf's search context is already in the action context. */
function leafContextApplied(leaf, actionContext) {
    const wanted = leaf?.context || {};
    return Object.keys(wanted).every((key) => actionContext[key] === wanted[key]);
}

/**
 * NAV-GROUPS-001 — adapters let each business addon teach the grouped sidebar about its own
 * actions (which leaf an inner action belongs to) and its real badges, without the sidebar
 * depending on that addon. Shape (every key optional):
 *   {
 *     appXmlid: "tp_request.menu_root",           // root app the adapter speaks for
 *     ownsAction(action) -> boolean,              // inner action of that app (sets current app)
 *     leafXmlids(action, controllerModel) -> [],  // candidate leaf menu XML IDs, best first
 *     setup(sidebar) -> {
 *         badge(leaf) -> number, badgeTone(leaf) -> "is-warn"|"",
 *         hidden(leaf) -> boolean,   // ANN-NAV-004: page leaves the owning addon does not allow
 *     },
 *   }
 * `setup` runs inside the sidebar's own setup, so hooks/services are allowed there.
 * `hidden` only narrows what the server-filtered menus already allow; the business screens
 * re-check every permission on the server.
 */
export const navAdapters = registry.category("tp_nav_adapters");

const NAV_BODY_CLASSES = {
    shell: "o_tp_hr_shell",
    rail: "o_tp_hr_rail",
    mobile: "o_tp_hr_mobile",
    compact: "o_tp_hr_compact",
    reduceMotion: "o_tp_hr_reduce_motion",
};

export class TpNavPrefs extends TpHrPrefs {
    prefs = navPrefs;
    setDensity(density) {
        saveNavPrefs({ density });
    }
    setMotion(motion) {
        saveNavPrefs({ motion });
    }
    toggleCollapsed() {
        saveNavPrefs({ collapsed: !navPrefs.collapsed });
    }
    reset() {
        resetNavPrefs();
    }
}

function sectionOpenKey(section) {
    return `s:${section.key}`;
}
function subOpenKey(section, entry) {
    return `g:${section.key}:${entry.key}`;
}

/**
 * One left navigation for a whole business group (Nhân sự và Hành chính, Văn phòng số,
 * Lập KH và Báo cáo, Hội đồng quản trị). It reuses the TP HR sidebar shell (layout, rail,
 * mobile drawer, focus handling, user menu) and only changes the tree:
 *   section (accordion) → optional sub-group (accordion) → leaf.
 * The tree comes from the catalog resolved against the server-filtered menus, so it never
 * shows a function the user may not open, and it opens everything through the native menu and
 * action services (unsaved-form handling and breadcrumbs stay native).
 */
export class TpGroupSidebar extends TpHrSidebar {
    static template = "tp_hr_workspace.GroupSidebar";
    static components = { ...TpHrSidebar.components, TpNavPrefs };

    group = computed(() => {
        const key = this.navState?.groupKey;
        const spec = key ? NAV_GROUP_BY_KEY[key] : null;
        if (!spec || !isSidebarGroup(spec)) {
            return null;
        }
        const menus = indexMenus(this.menu.getMenuAsTree("root"));
        const group = resolveGroup(spec, menus, { release: navRelease(), debug: odoo.debug || "" });
        return group ? this.withoutHiddenLeaves(group) : null;
    });
    app = computed(() => {
        const group = this.group();
        return group ? { id: `nav:${group.key}`, xmlid: `tp_nav.${group.key}`, name: group.label } : null;
    });
    // The HR tree computeds are not used by this tree: keep them inert.
    entries = computed(() => []);
    leaves = computed(() => this.group()?.leaves || []);
    visibleSections = computed(() => {
        const group = this.group();
        if (!group) {
            return [];
        }
        const q = fold(this.state.query);
        if (!q) {
            return group.sections;
        }
        const out = [];
        for (const section of group.sections) {
            const sectionHit = fold(`${section.label} ${section.aliases}`).includes(q);
            if (sectionHit) {
                out.push(section);
                continue;
            }
            const entries = [];
            for (const entry of section.entries) {
                if (entry.type === "leaf") {
                    if (fold(entry.leaf.name).includes(q)) {
                        entries.push(entry);
                    }
                    continue;
                }
                const groupHit = fold(entry.name).includes(q);
                const leaves = entry.leaves.filter((l) => groupHit || fold(l.name).includes(q));
                if (leaves.length) {
                    entries.push({ ...entry, leaves });
                }
            }
            if (entries.length) {
                out.push({ ...section, direct: false, entries });
            }
        }
        return out;
    });

    get prefs() {
        return navPrefs;
    }
    get prefsComponent() {
        return TpNavPrefs;
    }
    get bodyClassConfig() {
        return NAV_BODY_CLASSES;
    }
    get sidebarId() {
        return "tp_nav_sidebar";
    }
    get searchInputId() {
        return "tp_nav_function_search";
    }
    get appTitle() {
        return this.group()?.label || "";
    }
    get isGroupSidebar() {
        return true;
    }
    saveAppPrefs(changes) {
        saveNavPrefs(changes);
    }
    resetAppPrefs() {
        resetNavPrefs();
    }

    setup() {
        this.navState = proxy({ groupKey: "", open: {}, activeKey: "", activeSection: "", hub: false });
        this.pendingKey = "";
        this.adapterHandles = [];
        super.setup();
        this.adapterHandles = navAdapters
            .getAll()
            .map((adapter) => ({ adapter, handle: adapter.setup ? adapter.setup(this) || null : null }));
        // A screen that switches its own page in place (Thông báo: inbox → created…) asks the
        // sidebar to re-read the current action instead of waiting for the next action update.
        useBus(this.env.bus, "TP_NAV:SYNC", () => this.syncActive());
    }

    /** Drop the leaves an adapter hides; a section keeps its accordion shape (`direct`). */
    withoutHiddenLeaves(group) {
        const hidden = (leaf) => this.adapterHandles.some(({ handle }) => handle?.hidden?.(leaf));
        if (!this.adapterHandles.some(({ handle }) => handle?.hidden)) {
            return group;
        }
        const sections = [];
        for (const section of group.sections) {
            const entries = [];
            for (const entry of section.entries) {
                if (entry.type === "leaf") {
                    if (!hidden(entry.leaf)) {
                        entries.push(entry);
                    }
                    continue;
                }
                const leaves = entry.leaves.filter((l) => !hidden(l));
                if (leaves.length) {
                    entries.push({ ...entry, leaves });
                }
            }
            if (!entries.length) {
                continue;
            }
            const leaves = entries.flatMap((e) => (e.type === "leaf" ? [e.leaf] : e.leaves));
            sections.push({ ...section, entries, leaves, target: leaves[0] });
        }
        return {
            ...group,
            sections,
            leaves: sections.flatMap((s) => s.leaves),
        };
    }

    // ------------------------------------------------------------------
    // Shell
    // ------------------------------------------------------------------

    applyBodyClasses() {
        super.applyBodyClasses();
        const on = Boolean(this.app());
        document.body.classList.toggle("o_tp_nav_shell", on);
        if (!on) {
            clearNavContext();
        }
    }

    // ------------------------------------------------------------------
    // Which group / which leaf is on screen
    // ------------------------------------------------------------------

    adapterForApp(appXmlid) {
        return this.adapterHandles.find((h) => h.adapter.appXmlid === appXmlid)?.adapter || null;
    }

    detectGroupKey(current) {
        if (current?.tag === NAV_PAGE_TAG) {
            const key = current.params?.group || "";
            return isSidebarGroup(NAV_GROUP_BY_KEY[key]) ? key : "";
        }
        const appXmlid = this.menu.getCurrentApp()?.xmlid || "";
        if (isGroupedApp(appXmlid)) {
            return groupKeyForGroupedApp(appXmlid);
        }
        // An inner action of a grouped app opened from elsewhere (Home widget, notification):
        // make that app current, exactly like its legacy sidebar did.
        for (const { adapter } of this.adapterHandles) {
            if (adapter.appXmlid && adapter.ownsAction?.(current)) {
                const app = (this.menu.getApps?.() || []).find((a) => a.xmlid === adapter.appXmlid);
                if (app && !this.switchingApp) {
                    this.switchingApp = true;
                    try {
                        this.menu.setCurrentMenu(app);
                    } finally {
                        this.switchingApp = false;
                    }
                    return groupKeyForGroupedApp(adapter.appXmlid);
                }
            }
        }
        return "";
    }

    syncActive() {
        this.state.drawer = false;
        const current = this.action.currentController?.action;
        const key = this.detectGroupKey(current);
        if (key !== this.navState.groupKey) {
            this.navState.groupKey = key;
            this.navState.open = {}; // a group always starts collapsed (tile / switcher entry)
            this.navState.activeKey = "";
            this.navState.activeSection = "";
            this.state.query = "";
        }
        const group = this.group();
        if (!group) {
            this.navState.activeKey = "";
            this.navState.activeSection = "";
            this.navState.hub = false;
            clearNavContext();
            return;
        }
        const isNavPage = current?.tag === NAV_PAGE_TAG;
        this.navState.hub = isNavPage && !current.params?.section;
        if (this.navState.hub) {
            this.navState.activeKey = "";
            this.navState.activeSection = "";
            this.navState.open = {};
            this.publishContext(group, null, null);
            return;
        }
        if (isNavPage) {
            // Section status page ("Đang sử dụng" overview, "Chưa phát hành", "Chưa phát triển").
            const rawSection = current.params.section || "";
            const sectionKey = (rawSection && LEGACY_NAV_SECTION_MAP[`${group.key}:${rawSection}`]) || rawSection;
            let section = group.sections.find((s) => s.key === sectionKey) || null;
            let leaf =
                section?.leaves.find(
                    (l) => l.navKind === "page" && (!l.pageSectionKey || l.pageSectionKey === sectionKey)
                ) || null;
            if (!section && sectionKey) {
                leaf =
                    group.leaves.find(
                        (l) => l.pageSectionKey === sectionKey || l.actionXmlid === current?.xml_id
                    ) || null;
                section = leaf ? group.sections.find((s) => s.key === leaf.sectionKey) || null : null;
            }
            if (!this.pendingKey && section && this.navState.activeSection !== section.key) {
                this.navState.open = {};
            }
            this.navState.activeKey = leaf ? leaf.navKey : "";
            this.navState.activeSection = section ? section.key : "";
            if (section && !section.direct) {
                this.openSection(section, leaf);
            }
            const crumbSection = group.detailPages?.find((s) => s.key === sectionKey) || section;
            this.publishContext(group, crumbSection, leaf);
            return;
        }
        const pick = this.matchLeaf(group, current);
        if (!pick) {
            return; // e.g. a record opened from a list keeps the leaf the user came from
        }
        writeNavLastLeaf(group.key, pick.navKey);
        if (this.reapplyLeafContext(current, pick)) {
            return; // the leaf is reopened with its filter; the next UI update syncs again
        }
        const section = group.sections.find((s) => s.key === pick.sectionKey) || null;
        if (!this.pendingKey && section && this.navState.activeSection !== section.key) {
            // Deep link, F5, back/forward or a redirect: only the page's own section stays
            // open. A leaf the user clicked keeps the sections they opened themselves.
            this.navState.open = {};
        }
        this.navState.activeKey = pick.navKey;
        this.navState.activeSection = section ? section.key : "";
        if (section) {
            this.openSection(section, pick);
        }
        this.publishContext(group, section, pick);
    }

    /**
     * Leaves that share one action differ only by their search context (plans by quarter,
     * month, week). The URL keeps the action, not that context, so after F5 the list would
     * lose its filter while the sidebar still names the period. Reopen the leaf once, in
     * place of the restored action, so content and sidebar agree again.
     */
    reapplyLeafContext(current, leaf) {
        if (leaf.navKind !== "action" || !leaf.context || this.pendingKey) {
            return false;
        }
        if (leafContextApplied(leaf, current?.context || {})) {
            return false;
        }
        const controller = this.action.currentController;
        const stack = router.current.actionStack || [];
        if (leafContextRestored || !controller || stack.length > 1) {
            return false;
        }
        leafContextRestored = true;
        this.pendingKey = leaf.navKey;
        Promise.resolve(
            openNavLeaf({ menu: this.menu, action: this.action }, leaf, {
                stackPosition: "replaceCurrentAction",
            })
        ).finally(() => {
            this.pendingKey = "";
        });
        return true;
    }

    matchLeaf(group, current) {
        const leaves = group.leaves.filter((l) => l.navKind !== "page");
        const controllerModel = this.action.currentController?.props?.resModel || "";
        const isRelationalSubView = Boolean(
            controllerModel && current?.res_model && controllerModel !== current.res_model
        );
        let matches = current && !isRelationalSubView ? leaves.filter((l) => leafMatchesAction(l, current)) : [];
        if (matches.length > 1) {
            // Same action under several leaves (e.g. plans by period): the context decides.
            const withContext = matches.filter((l) => l.navKind === "action");
            if (withContext.length) {
                matches = withContext;
            }
            const actionCtx = current?.context || {};
            const sameContext = matches.filter((l) => leafContextApplied(l, actionCtx));
            if (sameContext.length) {
                matches = sameContext;
            }
        }
        const byXmlids = (xmlids) => {
            for (const xmlid of xmlids || []) {
                const hit = leaves.filter((l) => l.xmlid === xmlid || l.menuXmlid === xmlid);
                if (hit.length) {
                    return hit;
                }
            }
            return [];
        };
        // Server-built actions (drilldowns, smart buttons) name their leaf menu in the context.
        const ctx = !isRelationalSubView ? current?.context || {} : {};
        const hints = [ctx.tp_hr_leaf, ctx.tp_reporting_leaf, ctx.tp_nav_leaf].filter(Boolean);
        if (!matches.length && hints.length) {
            matches = byXmlids(hints);
        }
        if (!matches.length && (current || controllerModel)) {
            // Only the current app's adapter decides when it has one (an employee form opened
            // from Chấm công stays under Chấm công instead of jumping to Nhân sự).
            const appXmlid = this.menu.getCurrentApp()?.xmlid || "";
            const own = this.adapterHandles.filter((h) => h.adapter.appXmlid === appXmlid);
            for (const { adapter } of own.length ? own : this.adapterHandles) {
                if (adapter.leafXmlids) {
                    matches = byXmlids(adapter.leafXmlids(current, controllerModel));
                    if (matches.length) {
                        break;
                    }
                }
            }
        }
        if (!matches.length && this.pendingKey) {
            matches = leaves.filter((l) => l.navKey === this.pendingKey);
        }
        if (!matches.length && !this.navState.activeKey) {
            // Reload / deep link: this tab's last leaf in the group, else the breadcrumb root.
            const last = readNavLastLeaf(group.key);
            matches = leaves.filter((l) => l.navKey === last);
            if (!matches.length) {
                const root = router.current.actionStack?.[0]?.action;
                matches = leaves.filter(
                    (l) => root && (l.actionPath === root || String(l.actionID) === String(root))
                );
            }
        }
        if (!matches.length) {
            return null;
        }
        const last = readNavLastLeaf(group.key);
        return matches.find((m) => m.navKey === this.pendingKey) || matches.find((m) => m.navKey === last) || matches[0];
    }

    publishContext(group, section, leaf) {
        const parts = navCrumbParts(group, section, leaf);
        setNavContext({
            groupKey: group.key,
            groupLabel: group.label,
            groupHref: group.href,
            groupXmlid: group.hubXmlid,
            sectionLabel: parts[1] || "",
            pageLabel: parts[2] || "",
        });
    }

    activeLabel() {
        const group = this.group();
        if (!group) {
            return "";
        }
        if (this.navState.hub) {
            return "Trang nhóm";
        }
        const leaf = group.leaves.find((l) => l.navKey === this.navState.activeKey);
        return leaf?.name || group.label;
    }

    // ------------------------------------------------------------------
    // Accordion (toggle only — never navigates)
    // ------------------------------------------------------------------

    isSectionOpen(section) {
        if (this.state.query.trim()) {
            return true;
        }
        return Boolean(this.navState.open[sectionOpenKey(section)]);
    }
    isSubOpen(section, entry) {
        if (this.state.query.trim()) {
            return true;
        }
        return Boolean(this.navState.open[subOpenKey(section, entry)]);
    }
    openSection(section, leaf = null) {
        const open = { ...this.navState.open, [sectionOpenKey(section)]: true };
        if (leaf) {
            const entry = section.entries.find(
                (e) => e.type === "group" && e.leaves.some((l) => l.navKey === leaf.navKey)
            );
            if (entry) {
                open[subOpenKey(section, entry)] = true;
            }
        }
        this.navState.open = open;
    }
    toggleSection(section) {
        const key = sectionOpenKey(section);
        this.navState.open = { ...this.navState.open, [key]: !this.navState.open[key] };
    }
    toggleSub(section, entry) {
        const key = subOpenKey(section, entry);
        this.navState.open = { ...this.navState.open, [key]: !this.navState.open[key] };
    }
    onSectionClick(section) {
        if (this.rail()) {
            // Rail shows icons only: expand the navigation with this section open.
            this.navState.open = { ...this.navState.open, [sectionOpenKey(section)]: true };
            this.expand();
            return;
        }
        this.toggleSection(section);
    }

    isSectionActive(section) {
        return this.navState.activeSection === section.key;
    }
    isSubActive(entry) {
        return entry.leaves.some((l) => l.navKey === this.navState.activeKey);
    }
    isLeafActive(leaf) {
        return leaf.navKey === this.navState.activeKey;
    }

    // ------------------------------------------------------------------
    // Badges (real counts only, provided by the owning addon)
    // ------------------------------------------------------------------

    leafBadge(leaf) {
        let total = 0;
        for (const { handle } of this.adapterHandles) {
            total += Number(handle?.badge?.(leaf) || 0);
        }
        return total;
    }
    leafBadgeTone(leaf) {
        for (const { handle } of this.adapterHandles) {
            const tone = handle?.badgeTone?.(leaf);
            if (tone) {
                return tone;
            }
        }
        return "";
    }
    sectionBadge(section) {
        return section.leaves.reduce((sum, leaf) => sum + this.leafBadge(leaf), 0);
    }
    badgeText(n) {
        return n > 99 ? "99+" : String(n);
    }

    // ------------------------------------------------------------------
    // Navigation
    // ------------------------------------------------------------------

    onLeafClick(ev, leaf) {
        if (isModifiedNavClick(ev)) {
            return; // new tab/window: let the browser follow the real href
        }
        ev.preventDefault();
        const group = this.group();
        if (group) {
            writeNavLastLeaf(group.key, leaf.navKey);
        }
        this.pendingKey = leaf.navKey;
        this.closeDrawer();
        this.env.bus.trigger("TP_NAV:LEAF_CLICKED", { leaf });
        Promise.resolve(openNavLeaf({ menu: this.menu, action: this.action }, leaf)).finally(() => {
            this.pendingKey = "";
        });
    }

    onHubClick(ev) {
        const group = this.group();
        if (!group) {
            return;
        }
        this.onLeafClick(ev, group.hub);
    }

    openAiAssistant() {
        const ai = this.env.services?.tp_ai_assistant;
        if (!ai) {
            return;
        }
        this.closeDrawer();
        const surface = this.navState.activeSection === "attendance" ? "attendance" : "hr";
        ai.toggleDrawer({ surface, pageContext: { view: this.activeLabel() } });
    }
}

WebClient.components = { ...WebClient.components, TpGroupSidebar };
