import {
    Component,
    onMounted,
    onWillStart,
    onWillUnmount,
    proxy,
    signal,
    useListener,
    useProps,
} from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { router } from "@web/core/browser/router";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useSortable } from "@web/core/utils/sortable_owl";
import { uuid } from "@web/core/utils/strings";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { isFeatureReleased } from "@tp_branding/release_guard";
import { TpShareToDiscussDialog } from "../shared/share_to_discuss_dialog";
import { TpScheduleTaskDialog } from "./schedule_task_dialog";
import { TpTodoDetailDrawer } from "./todo_detail_drawer";

const BUCKETS = [
    { key: "today", label: "Hôm nay" },
    { key: "upcoming", label: "Sắp tới" },
    { key: "overdue", label: "Quá hạn" },
    { key: "all", label: "Tất cả" },
    { key: "done", label: "Hoàn thành" },
    { key: "archived", label: "Lưu trữ" },
];

const SOURCE_PILLS = [
    { key: "", label: "Tất cả nguồn" },
    { key: "self", label: "Tự tạo" },
    { key: "project", label: "Dự án" },
    { key: "meeting", label: "Cuộc họp" },
    { key: "request", label: "Yêu cầu" },
    { key: "chat", label: "Trao đổi" },
];

const PAGE_SIZES = [10, 20, 50, 100];

function resolveInitialTaskstate(props) {
    const path = browser.location?.pathname || "";
    const drillIdsRaw =
        props?.action?.params?.tp_drilldown_task_ids ||
        props?.action?.context?.tp_drilldown_task_ids ||
        [];
    const drillTaskIds = Array.isArray(drillIdsRaw)
        ? drillIdsRaw.map((x) => Number(x)).filter((n) => Number.isInteger(n) && n > 0)
        : [];
    const drillTitle = String(
        props?.action?.params?.tp_drilldown_title ||
            props?.action?.context?.tp_drilldown_title ||
            ""
    ).trim();

    if (
        /\/app\/ca-nhan\/cong-viec\/(tao-moi|new)$/.test(path) ||
        props?.resId === "new" ||
        props?.action?.params?.resId === "new" ||
        props?.action?.params?.openCreate ||
        props?.action?.context?.tp_open_create
    ) {
        return { taskId: 0, isNew: true, drillTaskIds, drillTitle };
    }
    const candidates = [
        props?.resId,
        props?.action?.params?.resId,
        props?.action?.params?.task_id,
        props?.action?.context?.default_task_id,
        props?.action?.context?.active_id,
        router.current?.task_id,
        router.current?.resId,
    ];
    for (const c of candidates) {
        const n = Number(c);
        if (Number.isInteger(n) && n > 0) {
            return { taskId: n, isNew: false, drillTaskIds, drillTitle };
        }
    }
    const m = path.match(/\/app\/ca-nhan\/cong-viec\/(\d+)/);
    if (m) {
        return { taskId: Number(m[1]), isNew: false, drillTaskIds, drillTitle };
    }
    return { taskId: 0, isNew: false, drillTaskIds, drillTitle };
}

function emptyFilters() {
    return {
        date_from: "",
        date_to: "",
        priority: "",
        source_kind: "",
        ownership: "",
        tag_id: 0,
        stage_id: 0,
        completion: "",
        assignee_id: 0,
        assigner_id: 0,
    };
}

export class TpPersonalTodoWorkspace extends Component {
    static template = "tp_personal_tools.TodoWorkspace";
    static components = { InlineErrors, TpTodoDetailDrawer };
    props = useProps();

    boardRef = signal.ref();
    listContainerRef = signal.ref();

    setup() {
        this.orm = useService("orm");
        this.ui = useService("ui");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.busService = useService("bus_service");
        this.BUCKETS = BUCKETS;
        this.SOURCE_PILLS = SOURCE_PILLS;
        this.PAGE_SIZES = PAGE_SIZES;
        this.tpIdentity = this.env.services?.tp_identity || null;

        const initialRoute = resolveInitialTaskstate(this.props);
        let savedViewMode = "";
        try {
            savedViewMode = browser.localStorage.getItem("tp_personal_todo_view_mode") || "";
        } catch {
            savedViewMode = "";
        }
        const defaultView = this.ui.isSmall
            ? "list"
            : ["board", "list"].includes(savedViewMode)
              ? savedViewMode
              : "board";

        this.searchTimer = null;
        this.loadSeq = 0;
        this.justDraggedUntil = 0;
        this.quickAddTokens = {};
        this.savedScrollPos = { boardLeft: 0, listTop: 0 };

        this.state = proxy({
            loading: true,
            loadError: null,
            bannerError: null,
            bannerAttempt: 0,
            bucket: "all",
            viewMode: defaultView,
            sortBy: "manual",
            searchQuery: "",
            filterPanelOpen: false,
            mobileSidebarOpen: false,
            sidebarCollapsed: false,
            sidebarExpanded: false,
            pendingFilters: emptyFilters(),
            appliedFilters: emptyFilters(),
            drilldownTaskIds: initialRoute.drillTaskIds,
            drilldownTitle: initialRoute.drillTitle,
            colleagues: [],
            assignerOptions: [],
            // Server data
            summary: {
                today: 0,
                overdue: 0,
                upcoming: 0,
                all_open: 0,
                done: 0,
                done_in_range: 0,
                archived: 0,
            },
            sourceCounts: {
                all: 0,
                self: 0,
                project: 0,
                meeting: 0,
                request: 0,
                chat: 0,
            },
            stages: [],
            tags: [],
            tasks: [],
            totalCount: 0,
            hasMore: false,
            page: 1,
            pageSize: 100,
            manualSortEnabled: true,
            // Quick-add & stage management
            quickAddStageId: 0,
            quickAddTitle: "",
            quickAddExpanded: false,
            quickAddDeadline: "",
            quickAddPriority: "0",
            quickAddNote: "",
            quickAddBusy: false,
            addingStage: false,
            newStageName: "",
            renamingStageId: 0,
            renamingStageName: "",
            openCardMenuId: 0,
            openStageMenuId: 0,
            // Detail drawer
            drawerOpen: Boolean(initialRoute.taskId || initialRoute.isNew),
            drawerTaskId: initialRoute.taskId,
            drawerIsNew: initialRoute.isNew,
            drawerDefaultStageId: 0,
        });

        // Sortable cards across and within personal stages
        useSortable({
            enable: () =>
                !this.ui.isSmall &&
                this.state.viewMode === "board" &&
                this.state.bucket !== "archived" &&
                this.state.manualSortEnabled,
            ref: this.boardRef,
            elements: ".tp-todo-card-draggable",
            handle: ".tp-todo-drag-handle",
            ignore: "button,input,a,select,textarea,.tp-todo-card-menu-wrap,.tp-todo-check-toggle",
            groups: () => ".tp-todo-column",
            connectGroups: () => true,
            cursor: "grabbing",
            placeholderClasses: ["tp-todo-drag-placeholder"],
            onDragStart: () => {
                this.state.openCardMenuId = 0;
                this.state.openStageMenuId = 0;
                this.state.bannerError = null;
            },
            onDragEnd: () => {
                this.justDraggedUntil = Date.now() + 280;
            },
            onDrop: (params) => this.onCardSortDrop(params),
        });

        // Sortable personal stage columns
        useSortable({
            enable: () => !this.ui.isSmall && this.state.viewMode === "board",
            ref: this.boardRef,
            elements: ".tp-todo-column-draggable",
            handle: ".tp-todo-col-drag-handle",
            cursor: "grabbing",
            placeholderClasses: ["tp-todo-col-placeholder"],
            onDragEnd: () => {
                this.justDraggedUntil = Date.now() + 280;
            },
            onDrop: (params) => this.onColumnSortDrop(params),
        });

        useListener(window, "pointerdown", (ev) => {
            if (this.state.openCardMenuId && !ev.target?.closest?.(".tp-todo-card-menu-wrap")) {
                this.state.openCardMenuId = 0;
            }
            if (this.state.openStageMenuId && !ev.target?.closest?.(".tp-todo-stage-menu-wrap")) {
                this.state.openStageMenuId = 0;
            }
        });

        this.onPopState = () => {
            const next = resolveInitialTaskstate({});
            if (next.isNew) {
                this.state.drawerIsNew = true;
                this.state.drawerTaskId = 0;
                this.state.drawerOpen = true;
            } else if (next.taskId) {
                this.state.drawerIsNew = false;
                this.state.drawerTaskId = next.taskId;
                this.state.drawerOpen = true;
            } else if ((browser.location?.pathname || "").startsWith("/app/ca-nhan/cong-viec")) {
                this.state.drawerOpen = false;
                this.state.drawerTaskId = 0;
                this.state.drawerIsNew = false;
            }
        };

        onWillStart(async () => {
            await Promise.all([this.loadWorkspace(), this.loadColleagueOptions()]);
        });

        // A meeting or trip changed: its member tasks may have changed with it. Wait for a quiet,
        // visible moment, and never interrupt a drag; open drawers keep what is being typed.
        this.scheduleTimer = null;
        this.onScheduleBus = () => {
            clearTimeout(this.scheduleTimer);
            this.scheduleTimer = setTimeout(() => {
                if (document.visibilityState === "visible" && Date.now() > this.justDraggedUntil) {
                    this.loadWorkspace({ silent: true });
                }
            }, 800 + Math.random() * 1200);
        };

        onMounted(() => {
            document.body.classList.add("o_tp_personal_todo_active");
            this.busService.subscribe("tp_personal_tools/schedule_updated", this.onScheduleBus);
            window.addEventListener("popstate", this.onPopState);
        });

        onWillUnmount(() => {
            document.body.classList.remove("o_tp_personal_todo_active");
            window.removeEventListener("popstate", this.onPopState);
            this.busService.unsubscribe("tp_personal_tools/schedule_updated", this.onScheduleBus);
            clearTimeout(this.scheduleTimer);
            if (this.searchTimer) {
                clearTimeout(this.searchTimer);
            }
        });
    }

    toggleSidebarRail() {
        if (typeof window !== "undefined" && window.innerWidth >= 768 && window.innerWidth < 1280) {
            this.state.sidebarExpanded = !this.state.sidebarExpanded;
        } else {
            this.state.sidebarCollapsed = !this.state.sidebarCollapsed;
        }
    }

    syncBrowserUrl(taskId = 0, isNew = false) {
        const base = "/app/ca-nhan/cong-viec";
        const targetPath = isNew ? `${base}/tao-moi` : taskId ? `${base}/${taskId}` : base;
        if (browser.location?.pathname !== targetPath) {
            try {
                browser.history.pushState(browser.history.state, "", targetPath + (browser.location.search || ""));
            } catch {
                // ignore in test mocks
            }
        }
    }

    async loadColleagueOptions() {
        try {
            const list = await this.orm.call("res.users", "tp_search_colleagues", ["", 40, true]);
            this.state.colleagues = Array.isArray(list) ? list : [];
        } catch {
            this.state.colleagues = [];
        }
    }

    async loadWorkspace({ silent = false } = {}) {
        const seq = ++this.loadSeq;
        this.state.loading = !silent;
        this.state.loadError = null;
        const f = this.state.appliedFilters;
        try {
            const res = await this.orm.call("project.task", "tp_get_personal_workspace", [
                {
                    bucket: this.state.bucket,
                    view_mode: this.state.viewMode,
                    sort_by: this.state.sortBy,
                    q: this.state.searchQuery,
                    date_from: f.date_from,
                    date_to: f.date_to,
                    priority: f.priority,
                    source_kind: f.source_kind,
                    ownership: f.ownership,
                    tag_ids: f.tag_id ? [Number(f.tag_id)] : [],
                    stage_id: Number(f.stage_id) || 0,
                    completion: f.completion,
                    assignee_id: Number(f.assignee_id) || 0,
                    assigner_id: Number(f.assigner_id) || 0,
                    task_ids: this.state.drilldownTaskIds,
                    page: this.state.page,
                    page_size: this.state.pageSize,
                },
            ]);
            if (seq !== this.loadSeq) {
                return;
            }
            this.state.summary = res.summary || this.state.summary;
            this.state.sourceCounts = res.source_counts || this.state.sourceCounts;
            this.state.stages = res.stages || [];
            this.state.tags = res.tags || [];
            this.state.assignerOptions = res.assigner_options || [];
            this.state.tasks = res.tasks || [];
            this.state.totalCount = res.total_count || 0;
            this.state.hasMore = Boolean(res.has_more);
            this.state.page = res.page || 1;
            this.state.pageSize = res.page_size || 100;
            this.state.manualSortEnabled = Boolean(res.manual_sort_enabled);
        } catch (err) {
            if (seq !== this.loadSeq) {
                return;
            }
            this.state.loadError = saveError(err, { verb: "tải danh sách việc cá nhân", write: false });
        } finally {
            if (seq === this.loadSeq) {
                this.state.loading = false;
            }
        }
    }

    bucketCount(key) {
        const s = this.state.summary;
        if (key === "today") return s.today;
        if (key === "upcoming") return s.upcoming;
        if (key === "overdue") return s.overdue;
        if (key === "all") return s.all_open;
        if (key === "done") return s.done;
        if (key === "archived") return s.archived;
        return 0;
    }

    selectBucket(key) {
        this.state.bucket = key;
        this.state.page = 1;
        this.state.mobileSidebarOpen = false;
        this.loadWorkspace();
    }

    selectSourceFilter(sourceKey) {
        const next = this.state.appliedFilters.source_kind === sourceKey && sourceKey !== "" ? "" : sourceKey;
        this.state.pendingFilters.source_kind = next;
        this.state.appliedFilters.source_kind = next;
        this.state.page = 1;
        this.loadWorkspace();
    }

    sourceCount(sourceKey) {
        const sc = this.state.sourceCounts || {};
        if (!sourceKey) {
            return sc.all || 0;
        }
        return sc[sourceKey] || 0;
    }

    get visibleSourcePills() {
        if (this.isDiscussReleased) {
            return this.SOURCE_PILLS;
        }
        return this.SOURCE_PILLS.filter((sp) => sp.key !== "chat");
    }

    get currentBucketLabel() {
        return this.BUCKETS.find((b) => b.key === this.state.bucket)?.label || "Tất cả";
    }

    isWaitingVerification(task) {
        if (!task) {
            return false;
        }
        if (task.needs_verification) {
            return true;
        }
        if (task.requires_verification && task.exec_report_state !== "verified") {
            const st = this.state.stages.find((s) => s.id === task.stage_id);
            return Boolean(st?.fold);
        }
        return false;
    }

    clearDrilldown() {
        this.state.drilldownTaskIds = [];
        this.state.drilldownTitle = "";
        this.state.page = 1;
        this.loadWorkspace();
    }

    setViewMode(mode) {
        this.state.viewMode = mode;
        this.state.page = 1;
        try {
            browser.localStorage.setItem("tp_personal_todo_view_mode", mode);
        } catch {
            // ignore storage errors
        }
        this.loadWorkspace();
    }

    onSortChange(ev) {
        this.state.sortBy = ev.target.value || "manual";
        this.state.page = 1;
        this.loadWorkspace();
    }

    switchToManualSort() {
        this.state.sortBy = "manual";
        this.state.page = 1;
        this.loadWorkspace();
    }

    onSearchInput(ev) {
        this.state.searchQuery = ev.target.value || "";
        this.state.page = 1;
        if (this.searchTimer) {
            clearTimeout(this.searchTimer);
        }
        this.searchTimer = setTimeout(() => {
            this.loadWorkspace();
        }, 220);
    }

    clearSearch() {
        this.state.searchQuery = "";
        this.state.page = 1;
        this.loadWorkspace();
    }

    get activeFilterChips() {
        const f = this.state.appliedFilters;
        const chips = [];
        if (this.state.searchQuery.trim()) {
            chips.push({ key: "q", label: `Từ khóa: "${this.state.searchQuery.trim()}"` });
        }
        if (f.date_from || f.date_to) {
            chips.push({
                key: "date",
                label: `Hạn: ${f.date_from || "…"} → ${f.date_to || "…"}`,
            });
        }
        if (f.priority !== "") {
            const pMap = { "0": "Bình thường", "1": "Trung bình", "2": "Cao", "3": "Khẩn cấp" };
            chips.push({ key: "priority", label: `Ưu tiên: ${pMap[f.priority] || f.priority}` });
        }
        if (f.source_kind) {
            const sMap = {
                self: "Tự tạo",
                project: "Dự án",
                meeting: "Cuộc họp",
                request: "Yêu cầu",
                chat: "Trao đổi",
            };
            chips.push({ key: "source_kind", label: `Nguồn: ${sMap[f.source_kind] || f.source_kind}` });
        }
        if (Number(f.tag_id)) {
            const tg = this.state.tags.find((t) => t.id === Number(f.tag_id));
            chips.push({ key: "tag_id", label: `Nhãn: ${tg ? tg.name : f.tag_id}` });
        }
        if (Number(f.stage_id)) {
            const st = this.state.stages.find((s) => s.id === Number(f.stage_id));
            chips.push({ key: "stage_id", label: `Giai đoạn: ${st ? st.name : f.stage_id}` });
        }
        if (f.completion) {
            const cMap = {
                open: "Đang thực hiện",
                reported_done: "Đã báo xong (chờ xác nhận)",
                done: "Đã hoàn thành",
            };
            chips.push({
                key: "completion",
                label: `Trạng thái: ${cMap[f.completion] || f.completion}`,
            });
        }
        if (f.ownership) {
            chips.push({
                key: "ownership",
                label: f.ownership === "self_created" ? "Phạm vi: Tôi tự tạo" : "Phạm vi: Được giao cho tôi",
            });
        }
        if (Number(f.assigner_id)) {
            const asg = this.state.assignerOptions.find((a) => a.user_id === Number(f.assigner_id));
            chips.push({
                key: "assigner_id",
                label: `Người giao: ${asg ? asg.name : f.assigner_id}`,
            });
        }
        if (Number(f.assignee_id)) {
            const col = this.state.colleagues.find((c) => c.user_id === Number(f.assignee_id));
            chips.push({ key: "assignee_id", label: `Người liên quan: ${col ? col.name : f.assignee_id}` });
        }
        return chips;
    }

    applyFilters() {
        const p = this.state.pendingFilters;
        if (p.date_from && p.date_to && p.date_from > p.date_to) {
            this.state.bannerAttempt++;
            this.state.bannerError = {
                kind: "validation",
                title: "Khoảng ngày chưa hợp lệ",
                message: "Ngày bắt đầu không được lớn hơn ngày kết thúc.",
            };
            return;
        }
        this.state.bannerError = null;
        this.state.appliedFilters = { ...p };
        this.state.page = 1;
        this.state.filterPanelOpen = false;
        this.loadWorkspace();
    }

    resetAllFilters() {
        this.state.pendingFilters = emptyFilters();
        this.state.appliedFilters = emptyFilters();
        this.state.searchQuery = "";
        this.state.page = 1;
        this.state.bannerError = null;
        this.loadWorkspace();
    }

    removeFilterChip(key) {
        if (key === "q") {
            this.state.searchQuery = "";
        } else if (key === "date") {
            this.state.pendingFilters.date_from = "";
            this.state.pendingFilters.date_to = "";
            this.state.appliedFilters.date_from = "";
            this.state.appliedFilters.date_to = "";
        } else if (key in this.state.appliedFilters) {
            const resetVal = typeof emptyFilters()[key] === "number" ? 0 : "";
            this.state.pendingFilters[key] = resetVal;
            this.state.appliedFilters[key] = resetVal;
        }
        this.state.page = 1;
        this.loadWorkspace();
    }

    tasksForStage(stageId) {
        return this.state.tasks.filter((t) => t.stage_id === stageId);
    }

    get totalPages() {
        return Math.max(1, Math.ceil((this.state.totalCount || 0) / (this.state.pageSize || 100)));
    }

    changePage(nextPage) {
        const clamped = Math.max(1, Math.min(nextPage, this.totalPages));
        if (clamped !== this.state.page) {
            this.state.page = clamped;
            this.loadWorkspace();
        }
    }

    changePageSize(ev) {
        this.state.pageSize = Number(ev.target.value) || 100;
        this.state.page = 1;
        this.loadWorkspace();
    }

    // --- Quick Add & Drawer ---
    openCreateDrawer(stageId = 0) {
        this.captureScrollPosition();
        this.state.drawerDefaultStageId = stageId || (this.state.stages[0]?.id ?? 0);
        this.state.drawerTaskId = 0;
        this.state.drawerIsNew = true;
        this.state.drawerOpen = true;
        this.syncBrowserUrl(0, true);
    }

    openTaskDetail(task, ev) {
        if (Date.now() < this.justDraggedUntil) {
            return;
        }
        if (ev?.target?.closest?.("button,input,a,.tp-todo-card-menu-wrap,.tp-todo-check-toggle")) {
            return;
        }
        this.captureScrollPosition();
        this.state.drawerTaskId = task.id;
        this.state.drawerIsNew = false;
        this.state.drawerOpen = true;
        this.syncBrowserUrl(task.id, false);
    }

    closeDrawer(resetUrl = false) {
        this.state.drawerOpen = false;
        this.state.drawerTaskId = 0;
        this.state.drawerIsNew = false;
        if (resetUrl) {
            this.syncBrowserUrl(0, false);
        }
        this.restoreScrollPosition();
    }

    captureScrollPosition() {
        this.savedScrollPos = {
            boardLeft: this.boardRef()?.scrollLeft || 0,
            listTop: this.listContainerRef()?.scrollTop || 0,
        };
    }

    restoreScrollPosition() {
        const snap = this.savedScrollPos || { boardLeft: 0, listTop: 0 };
        requestAnimationFrame(() => {
            const board = this.boardRef();
            if (board) {
                board.scrollLeft = snap.boardLeft;
            }
            const list = this.listContainerRef();
            if (list) {
                list.scrollTop = snap.listTop;
            }
        });
    }

    startQuickAdd(stageId) {
        this.state.quickAddStageId = stageId;
        this.state.quickAddTitle = "";
        this.state.quickAddExpanded = false;
        this.state.quickAddDeadline = "";
        this.state.quickAddPriority = "0";
        this.state.quickAddNote = "";
        this.quickAddTokens[stageId] = uuid();
    }

    async submitQuickAdd(stageId) {
        const title = this.state.quickAddTitle.trim();
        if (!title || this.state.quickAddBusy) {
            return;
        }
        const token = this.quickAddTokens[stageId] || uuid();
        this.quickAddTokens[stageId] = token;
        this.state.quickAddBusy = true;
        this.state.bannerError = null;
        try {
            const createPayload = { name: title, stage_id: stageId };
            if (this.state.quickAddDeadline) {
                createPayload.deadline_iso = this.state.quickAddDeadline;
            }
            if (this.state.quickAddPriority && this.state.quickAddPriority !== "0") {
                createPayload.priority = this.state.quickAddPriority;
            }
            if (this.state.quickAddNote.trim()) {
                createPayload.note_text = this.state.quickAddNote.trim();
            }
            await this.orm.call("project.task", "tp_create_personal_task", [
                createPayload,
                token,
            ]);
            this.quickAddTokens[stageId] = uuid();
            this.state.quickAddTitle = "";
            this.state.quickAddDeadline = "";
            this.state.quickAddPriority = "0";
            this.state.quickAddNote = "";
            this.state.quickAddExpanded = false;
            await this.loadWorkspace();
        } catch (err) {
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, { verb: "thêm nhanh công việc" });
        } finally {
            this.state.quickAddBusy = false;
        }
    }

    onQuickAddKeydown(stageId, ev) {
        if (ev.isComposing || ev.keyCode === 229) {
            return;
        }
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.submitQuickAdd(stageId);
        } else if (ev.key === "Escape") {
            this.state.quickAddStageId = 0;
            this.state.quickAddTitle = "";
        }
    }

    async toggleTaskDone(task, ev) {
        ev?.stopPropagation?.();
        if (
            task.requires_verification &&
            !task.is_done &&
            !(task.can_verify && task.exec_report_state === "reported_done")
        ) {
            this.openTaskDetail(task);
            return;
        }
        const prev = task.is_done;
        task.is_done = !prev;
        this.state.bannerError = null;
        try {
            await this.orm.call("project.task", "tp_toggle_personal_task_done", [
                task.id,
                task.is_done,
            ]);
            await this.loadWorkspace();
        } catch (err) {
            task.is_done = prev;
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, {
                verb: "cập nhật trạng thái hoàn thành",
                note: "Trạng thái trước đó đã được khôi phục.",
            });
        }
    }

    // --- Drag & Drop + Accessible/Mobile Alternatives ---
    async onCardSortDrop({ element, group, previous, next }) {
        const taskId = Number(element?.dataset?.taskId || 0);
        const targetStageId = Number(group?.dataset?.stageId || 0);
        if (!taskId || !targetStageId) {
            return;
        }
        const prevId = Number(previous?.dataset?.taskId || 0);
        const nextId = Number(next?.dataset?.taskId || 0);

        const snapshot = this.state.tasks.map((t) => ({ ...t }));
        const movedTask = this.state.tasks.find((t) => t.id === taskId);
        if (!movedTask) {
            return;
        }

        // Compute new ordered IDs in target stage
        const targetList = this.state.tasks
            .filter((t) => t.stage_id === targetStageId && t.id !== taskId)
            .map((t) => t.id);

        let insertIdx = targetList.length;
        if (prevId && targetList.includes(prevId)) {
            insertIdx = targetList.indexOf(prevId) + 1;
        } else if (nextId && targetList.includes(nextId)) {
            insertIdx = targetList.indexOf(nextId);
        } else if (!prevId) {
            insertIdx = 0;
        }
        targetList.splice(insertIdx, 0, taskId);

        // Optimistic update in UI, rolled back if backend fails
        const targetStage = this.state.stages.find((s) => s.id === targetStageId);
        movedTask.stage_id = targetStageId;
        if (targetStage) {
            movedTask.stage_name = targetStage.name;
        }
        const orderMap = new Map(targetList.map((id, idx) => [id, (idx + 1) * 10]));
        for (const t of this.state.tasks) {
            if (orderMap.has(t.id)) {
                t.personal_sequence = orderMap.get(t.id);
            }
        }
        const stageOrder = new Map(this.state.stages.map((s, i) => [s.id, i]));
        this.state.tasks.sort(
            (a, b) =>
                (stageOrder.get(a.stage_id) ?? 999) - (stageOrder.get(b.stage_id) ?? 999) ||
                a.personal_sequence - b.personal_sequence ||
                b.id - a.id
        );

        try {
            await this.orm.call("project.task", "tp_move_personal_task", [
                taskId,
                targetStageId,
                targetList,
            ]);
        } catch (err) {
            this.state.tasks = snapshot;
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, {
                verb: "sắp xếp công việc",
                note: "Đã khôi phục vị trí cũ trong bảng việc.",
            });
        }
    }

    async moveTaskByMenu(task, targetStageId, position = "keep") {
        this.state.openCardMenuId = 0;
        const snapshot = this.state.tasks.map((t) => ({ ...t }));
        const stageTasks = this.state.tasks
            .filter((t) => t.stage_id === targetStageId)
            .map((t) => t.id);

        let ordered = stageTasks.filter((id) => id !== task.id);
        const curIdx = stageTasks.indexOf(task.id);

        if (position === "top") {
            ordered.unshift(task.id);
        } else if (position === "bottom") {
            ordered.push(task.id);
        } else if (position === "up" && curIdx > 0) {
            ordered.splice(curIdx - 1, 0, task.id);
        } else if (position === "down" && curIdx >= 0 && curIdx < stageTasks.length - 1) {
            ordered.splice(curIdx + 1, 0, task.id);
        } else {
            ordered.unshift(task.id);
        }

        try {
            await this.orm.call("project.task", "tp_move_personal_task", [
                task.id,
                targetStageId,
                ordered,
            ]);
            await this.loadWorkspace();
        } catch (err) {
            this.state.tasks = snapshot;
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, {
                verb: "di chuyển công việc",
                note: "Đã khôi phục vị trí cũ.",
            });
        }
    }

    async onColumnSortDrop({ element, previous, next }) {
        const stageId = Number(element?.dataset?.stageId || 0);
        if (!stageId) {
            return;
        }
        const prevId = Number(previous?.dataset?.stageId || 0);
        const nextId = Number(next?.dataset?.stageId || 0);
        const snapshot = this.state.stages.map((s) => ({ ...s }));
        const ids = this.state.stages.filter((s) => s.id !== stageId).map((s) => s.id);
        let idx = ids.length;
        if (prevId && ids.includes(prevId)) {
            idx = ids.indexOf(prevId) + 1;
        } else if (nextId && ids.includes(nextId)) {
            idx = ids.indexOf(nextId);
        } else if (!prevId) {
            idx = 0;
        }
        ids.splice(idx, 0, stageId);
        const map = new Map(this.state.stages.map((s) => [s.id, s]));
        this.state.stages = ids.map((id) => map.get(id)).filter(Boolean);

        try {
            await this.orm.call("project.task", "tp_manage_personal_stage", [
                "reorder",
                0,
                { stage_ids: ids },
            ]);
        } catch (err) {
            this.state.stages = snapshot;
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, {
                verb: "sắp xếp giai đoạn",
                note: "Thứ tự cột đã khôi phục như cũ.",
            });
        }
    }

    // --- Stage Actions ---
    async createNewStage() {
        const clean = this.state.newStageName.trim();
        if (!clean) {
            return;
        }
        try {
            await this.orm.call("project.task", "tp_manage_personal_stage", [
                "create",
                0,
                { name: clean },
            ]);
            this.state.newStageName = "";
            this.state.addingStage = false;
            await this.loadWorkspace();
        } catch (err) {
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, { verb: "tạo giai đoạn mới" });
        }
    }

    startRenameStage(stage) {
        this.state.openStageMenuId = 0;
        this.state.renamingStageId = stage.id;
        this.state.renamingStageName = stage.name;
    }

    async saveRenameStage(stageId) {
        const clean = this.state.renamingStageName.trim();
        if (!clean) {
            this.state.renamingStageId = 0;
            return;
        }
        try {
            await this.orm.call("project.task", "tp_manage_personal_stage", [
                "rename",
                stageId,
                { name: clean },
            ]);
            this.state.renamingStageId = 0;
            await this.loadWorkspace();
        } catch (err) {
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, { verb: "đổi tên giai đoạn" });
        }
    }

    async toggleFoldStage(stage) {
        this.state.openStageMenuId = 0;
        try {
            await this.orm.call("project.task", "tp_manage_personal_stage", [
                "toggle_fold",
                stage.id,
                {},
            ]);
            await this.loadWorkspace();
        } catch (err) {
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, { verb: "thu gọn giai đoạn" });
        }
    }

    confirmDeleteStage(stage) {
        this.state.openStageMenuId = 0;
        this.dialog.add(ConfirmationDialog, {
            title: "Xóa giai đoạn cá nhân",
            body: `Xóa giai đoạn "${stage.name}"? Các công việc đang nằm trong cột này sẽ tự động chuyển sang giai đoạn liền kề của bạn.`,
            confirmLabel: "Xóa giai đoạn",
            cancelLabel: "Hủy",
            confirm: async () => {
                try {
                    await this.orm.call("project.task", "tp_manage_personal_stage", [
                        "delete",
                        stage.id,
                        {},
                    ]);
                    await this.loadWorkspace();
                } catch (err) {
                    this.state.bannerAttempt++;
                    this.state.bannerError = saveError(err, { verb: "xóa giai đoạn" });
                }
            },
        });
    }

    // --- Card Shortcut Menus ---
    scheduleTaskFromCard(task) {
        this.state.openCardMenuId = 0;
        this.dialog.add(TpScheduleTaskDialog, {
            task,
            onScheduled: () => this.loadWorkspace(),
        });
    }

    get isDiscussReleased() {
        return isFeatureReleased("personal_tools.discuss");
    }

    shareTaskFromCard(task) {
        this.state.openCardMenuId = 0;
        if (!this.isDiscussReleased) {
            return;
        }
        this.dialog.add(TpShareToDiscussDialog, {
            targetModel: "project.task",
            targetId: task.id,
            targetTitle: task.name,
        });
    }

    async archiveTaskFromCard(task) {
        this.state.openCardMenuId = 0;
        try {
            await this.orm.call("project.task", "tp_archive_personal_task", [
                task.id,
                !task.active,
            ]);
            this.notification.add(
                task.active ? "Đã chuyển công việc vào Lưu trữ." : "Đã khôi phục công việc.",
                { type: "success" }
            );
            await this.loadWorkspace();
        } catch (err) {
            this.state.bannerAttempt++;
            this.state.bannerError = saveError(err, { verb: "lưu trữ công việc" });
        }
    }

    onNewStageKeydown(ev) {
        if (!ev.isComposing && ev.key === "Enter") {
            ev.preventDefault();
            this.createNewStage();
        }
    }

    toggleSidebarStageFilter(stageId) {
        const next = Number(this.state.appliedFilters.stage_id) === stageId ? 0 : stageId;
        this.state.pendingFilters.stage_id = next;
        this.state.appliedFilters.stage_id = next;
        this.state.page = 1;
        this.state.mobileSidebarOpen = false;
        this.loadWorkspace();
    }

    onRenameStageKeydown(stageId, ev) {
        if (ev.key === "Enter") {
            this.saveRenameStage(stageId);
        } else if (ev.key === "Escape") {
            this.state.renamingStageId = 0;
        }
    }

    onCardKeydown(task, ev) {
        if (ev.key === "Enter" && ev.target === ev.currentTarget) {
            this.openTaskDetail(task, ev);
        }
    }

    toggleCardMenu(taskId, ev) {
        ev.stopPropagation();
        this.state.openCardMenuId = this.state.openCardMenuId === taskId ? 0 : taskId;
    }

    openDetailFromMenu(task) {
        this.state.openCardMenuId = 0;
        this.openTaskDetail(task);
    }

    onDrawerTagCreated(tg) {
        if (!this.state.tags.some((t) => t.id === tg.id)) {
            this.state.tags = [...this.state.tags, tg];
        }
    }
}

registry.category("actions").add("tp_personal_tools.todo_workspace", TpPersonalTodoWorkspace);
