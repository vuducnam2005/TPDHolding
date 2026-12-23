import { proxy } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { _t } from "@web/core/l10n/translation";
import { post } from "@web/core/network/http_service";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { imageUrl, redirect } from "@web/core/utils/urls";
import { session } from "@web/session";

/**
 * Compute deterministic 1-2 character uppercase initials from a display name.
 * Falls back to "?" when no non-whitespace letter exists.
 */
export function computeInitials(name) {
    const parts = String(name || "")
        .trim()
        .split(/[\s·/,-]+/)
        .filter(Boolean);
    if (!parts.length) {
        return "?";
    }
    if (parts.length === 1) {
        return parts[0].slice(0, 1).toUpperCase();
    }
    return (parts[0].slice(0, 1) + parts[parts.length - 1].slice(0, 1)).toUpperCase();
}

const AVATAR_MODELS = new Set(["res.partner", "res.users", "hr.employee", "hr.employee.public"]);
const AVATAR_FIELDS = new Set(["image_1920", "image_1024", "image_512", "image_256", "image_128", "avatar_1920", "avatar_1024", "avatar_512", "avatar_256", "avatar_128"]);

export function parseAvatarUrlInfo(rawUrl) {
    const text = String(rawUrl || "").trim();
    if (!text) {
        return null;
    }
    let urlObj;
    try {
        urlObj = new URL(text, "http://localhost");
    } catch {
        return null;
    }
    const path = urlObj.pathname || "";
    let model = "";
    let id = 0;
    let field = "avatar_128";
    const pathMatch = path.match(/^\/web\/image\/([a-zA-Z0-9_.]+)\/(\d+)\/([a-zA-Z0-9_]+)/);
    if (pathMatch) {
        model = pathMatch[1];
        id = Number(pathMatch[2]) || 0;
        field = pathMatch[3] || "avatar_128";
    } else if (path === "/web/image") {
        model = String(urlObj.searchParams.get("model") || "");
        id = Number(urlObj.searchParams.get("id") || 0) || 0;
        field = String(urlObj.searchParams.get("field") || "avatar_128");
    }
    if (!AVATAR_MODELS.has(model) || !id || !AVATAR_FIELDS.has(field)) {
        return null;
    }
    return { model, id, field, urlObj };
}

function parseVersionSeq(version) {
    const raw = String(version || "").trim();
    const dash = raw.indexOf("-");
    if (dash <= 0) {
        return -1;
    }
    const n = Number(raw.slice(0, dash));
    return Number.isFinite(n) && n >= 0 ? n : -1;
}

/**
 * Convert an Odoo write_date string or server version token into a stable cache-busting query token.
 */
function cacheBuster(writeDate, revision, serverVersion) {
    if (serverVersion) {
        return String(serverVersion);
    }
    if (writeDate && revision) {
        return `${writeDate}-${revision}`;
    }
    if (writeDate) {
        return String(writeDate);
    }
    return revision ? String(revision) : undefined;
}

function bucketForModel(model) {
    if (model === "res.partner") {
        return "partner";
    }
    if (model === "res.users") {
        return "user";
    }
    if (model === "hr.employee" || model === "hr.employee.public") {
        return "employee";
    }
    return "";
}

/**
 * Execute native Odoo logout with explicit failure notification.
 * Keeps native dirty-form beforeunload behavior and never fakes logout on error.
 */
export async function performNativeLogout({ notification, pwa } = {}) {
    let route = "/web/session/logout";
    if (pwa?.isScopedApp && pwa.startUrl) {
        route += `?redirect=${encodeURIComponent(pwa.startUrl)}`;
    }
    try {
        browser.navigator.serviceWorker?.controller?.postMessage("user_logout");
        const url = await post(route, { csrf_token: odoo.csrf_token }, "url");
        if (!url || typeof url !== "string") {
            throw new Error("Missing logout redirect URL");
        }
        redirect(url);
        return true;
    } catch {
        notification?.add(_t("Không thể đăng xuất. Vui lòng thử lại."), {
            title: _t("Đăng xuất thất bại"),
            type: "danger",
        });
        return false;
    }
}

/**
 * Open the user's self-service personal profile via a registered workspace handler
 * (e.g. TP HR full profile) or fall back to the TANPHAT ONE account workspace.
 */
export async function openPersonalProfileAction(env) {
    const action = env.services?.action;
    const orm = env.services?.orm;
    const notification = env.services?.notification;
    try {
        const providerRegistry = registry.category("tp_personal_profile");
        const handler = providerRegistry.contains("handler")
            ? providerRegistry.get("handler")
            : null;
        if (typeof handler === "function") {
            return await handler(env);
        }
        if (orm && action && user.userId) {
            return await action.doAction("tp_web_login.action_account_security");
        }
        return false;
    } catch {
        notification?.add(_t("Không thể mở thông tin cá nhân. Vui lòng thử lại."), {
            title: _t("Lỗi mở hồ sơ"),
            type: "danger",
        });
        return false;
    }
}

export const tpIdentityService = {
    dependencies: ["bus_service", "orm"],
    start(env, deps) {
        const state = proxy({
            overridePartnerId: null,
            overrideName: "",
            overrideWriteDate: "",
            overrideVersion: "",
            revision: 0,
            avatarFailed: false,
            failedVersion: "",
            loggingOut: false,
            versions: { partner: {}, user: {}, employee: {} },
            failedUrls: {},
            versionSeq: 0,
        });

        const busService = deps?.bus_service || env.services?.bus_service;
        const orm = deps?.orm || env.services?.orm;
        const trackedIds = { partner: new Set(), user: new Set(), employee: new Set() };
        const seededKeys = new Set();
        const pendingSeed = { partner: new Set(), user: new Set(), employee: new Set() };
        const changeListeners = new Set();
        let activeSyncSeq = 0;
        let lastSyncTs = 0;
        let syncPromise = null;
        let seedTimer = null;
        let destroyed = false;

        // Hydrate authoritative avatar version immediately from session_info so the very first render
        // after login or F5 never falls back to stale res.users.write_date under 1-year immutable cache.
        const initialVer = String(session?.tp_avatar_version || "").trim();
        if (initialVer) {
            const initialHasImage =
                session?.tp_avatar_has_image !== undefined
                    ? Boolean(session.tp_avatar_has_image)
                    : !initialVer.endsWith("-0");
            const initPid = user.partnerId || session?.partner_id || 0;
            const initUid = user.userId || session?.uid || 0;
            const initEid = Number(session?.tp_employee_id || 0) || 0;
            state.overridePartnerId = initPid || null;
            state.overrideVersion = initialVer;
            if (initPid) {
                state.versions.partner[String(initPid)] = { version: initialVer, hasImage: initialHasImage };
                seededKeys.add(`partner:${initPid}`);
            }
            if (initUid) {
                state.versions.user[String(initUid)] = { version: initialVer, hasImage: initialHasImage };
                seededKeys.add(`user:${initUid}`);
            }
            if (initEid) {
                state.versions.employee[String(initEid)] = { version: initialVer, hasImage: initialHasImage };
                seededKeys.add(`employee:${initEid}`);
            }
        }

        const notifyListeners = (items) => {
            for (const listener of [...changeListeners]) {
                try {
                    listener(items);
                } catch {
                    // Isolate UI listener errors
                }
            }
        };

        const syncMailStoreRecords = (item) => {
            try {
                const store = env.services?.["mail.store"];
                if (!store) {
                    return;
                }
                if (item.partner_id) {
                    const pRec = store["res.partner"]?.get?.(item.partner_id);
                    if (pRec) {
                        pRec.tp_avatar_version = item.version || pRec.tp_avatar_version;
                    }
                    if (store.self_user?.partner_id?.id === item.partner_id) {
                        store.self_user.partner_id.tp_avatar_version = item.version || "";
                    }
                }
                for (const uid of item.user_ids || []) {
                    const uRec = store["res.users"]?.get?.(uid);
                    if (uRec) {
                        uRec.tp_avatar_version = item.version || uRec.tp_avatar_version;
                    }
                }
            } catch {
                // mail store is optional
            }
        };

        const applyEntityVersion = (model, id, version, hasImage = null) => {
            const bucket = bucketForModel(model);
            const rid = Number(id);
            const nextVer = String(version || "");
            if (!bucket || !rid || !nextVer) {
                return false;
            }
            const key = String(rid);
            seededKeys.add(`${bucket}:${key}`);
            const existing = state.versions[bucket][key];
            const existingSeq = parseVersionSeq(existing?.version);
            const nextSeq = parseVersionSeq(nextVer);
            // Ignore stale/out-of-order responses carrying older monotonic version numbers
            if (existingSeq >= 0 && nextSeq >= 0 && nextSeq < existingSeq) {
                return false;
            }
            const nextHas =
                hasImage === null || hasImage === undefined
                    ? existing?.version === nextVer
                        ? existing?.hasImage ?? null
                        : nextVer.endsWith("-0")
                          ? false
                          : null
                    : Boolean(hasImage);
            if (existing?.version === nextVer && existing?.hasImage === nextHas) {
                return false;
            }
            state.versions[bucket][key] = { version: nextVer, hasImage: nextHas };
            for (const m of bucket === "employee" ? ["hr.employee", "hr.employee.public"] : [model]) {
                const failKey = `${m}:${rid}`;
                if (state.failedUrls[failKey] !== undefined && state.failedUrls[failKey] !== nextVer) {
                    delete state.failedUrls[failKey];
                }
            }
            state.versionSeq += 1;
            return true;
        };

        const applyAvatarItems = (rawItems) => {
            const list = Array.isArray(rawItems) ? rawItems : [];
            let touched = false;
            const selfPartnerId = user.partnerId || null;
            const selfUserId = user.userId || null;
            for (const item of list) {
                if (!item || !item.version) {
                    continue;
                }
                const hasImage = item.has_image !== undefined ? Boolean(item.has_image) : !String(item.version).endsWith("-0");
                if (item.partner_id) {
                    if (applyEntityVersion("res.partner", item.partner_id, item.version, hasImage)) {
                        touched = true;
                    }
                }
                for (const uid of item.user_ids || []) {
                    if (applyEntityVersion("res.users", uid, item.version, hasImage)) {
                        touched = true;
                    }
                }
                if (item.employee_id) {
                    if (applyEntityVersion("hr.employee", item.employee_id, item.version, hasImage)) {
                        touched = true;
                    }
                }
                const matchesSelf =
                    (selfPartnerId && Number(item.partner_id) === Number(selfPartnerId)) ||
                    (selfUserId && Array.isArray(item.user_ids) && item.user_ids.map(Number).includes(Number(selfUserId)));
                if (matchesSelf) {
                    state.overridePartnerId = selfPartnerId;
                    if (state.overrideVersion !== item.version) {
                        state.overrideVersion = String(item.version);
                        state.revision += 1;
                    }
                    state.avatarFailed = false;
                    state.failedVersion = "";
                }
                syncMailStoreRecords(item);
            }
            if (touched) {
                notifyListeners(list);
            }
        };

        const onIdentityChanged = (payload) => {
            if (!payload || !user.partnerId || payload.partner_id !== user.partnerId) {
                return;
            }
            state.overridePartnerId = payload.partner_id;
            if (payload.name) {
                state.overrideName = String(payload.name);
                try {
                    user.name = state.overrideName;
                } catch {
                    // user may be frozen/getter-only in tests
                }
            }
            if (payload.write_date) {
                state.overrideWriteDate = String(payload.write_date);
                try {
                    user.writeDate = state.overrideWriteDate;
                } catch {
                    // ignore in mocked environments
                }
            }
            if (payload.version) {
                state.overrideVersion = String(payload.version);
                applyAvatarItems([payload]);
            }
            state.revision += 1;
            state.avatarFailed = false;
            state.failedVersion = "";

            try {
                const selfUser = env.services?.["mail.store"]?.self_user;
                if (selfUser) {
                    if (payload.name) {
                        selfUser.name = String(payload.name);
                        if (selfUser.partner_id) {
                            selfUser.partner_id.name = String(payload.name);
                        }
                    }
                    if (payload.write_date && selfUser.partner_id) {
                        selfUser.partner_id.write_date = String(payload.write_date);
                    }
                }
            } catch {
                // mail store is optional
            }
        };

        const onAvatarChangedBatch = (payload) => {
            if (!payload || !Array.isArray(payload.items)) {
                return;
            }
            applyAvatarItems(payload.items);
        };

        const trackEntity = (model, id) => {
            const bucket = bucketForModel(model);
            const rid = Number(id);
            if (!bucket || !rid) {
                return;
            }
            const set = trackedIds[bucket];
            if (set.has(rid)) {
                return;
            }
            if (set.size >= 150) {
                const first = set.values().next().value;
                set.delete(first);
            }
            set.add(rid);
        };

        const applyRpcVersionsMap = (res) => {
            if (!res || typeof res !== "object") {
                return;
            }
            const collected = [];
            for (const [idStr, info] of Object.entries(res["res.partner"] || {})) {
                if (applyEntityVersion("res.partner", Number(idStr), info.version, info.has_image)) {
                    collected.push({ ...info, partner_id: Number(idStr), user_ids: [] });
                }
            }
            for (const [idStr, info] of Object.entries(res["res.users"] || {})) {
                const uid = Number(idStr);
                if (applyEntityVersion("res.users", uid, info.version, info.has_image)) {
                    collected.push({ ...info, user_ids: [uid] });
                }
                if (uid === Number(user.userId)) {
                    state.overrideVersion = String(info.version || state.overrideVersion);
                    state.avatarFailed = false;
                    state.failedVersion = "";
                }
            }
            for (const [idStr, info] of Object.entries(res["hr.employee"] || {})) {
                if (applyEntityVersion("hr.employee", Number(idStr), info.version, info.has_image)) {
                    collected.push({ ...info, employee_id: Number(idStr), user_ids: [] });
                }
            }
            if (collected.length) {
                notifyListeners(collected);
            }
        };

        const flushPendingSeed = async () => {
            seedTimer = null;
            if (destroyed || !orm || typeof orm.call !== "function") {
                return;
            }
            const takeBucket = (b) => {
                const ids = [...pendingSeed[b]].slice(0, 150);
                for (const id of ids) {
                    pendingSeed[b].delete(id);
                    seededKeys.add(`${b}:${id}`);
                }
                return ids;
            };
            const targets = {
                "res.partner": takeBucket("partner"),
                "res.users": takeBucket("user"),
                "hr.employee": takeBucket("employee"),
            };
            if (!targets["res.partner"].length && !targets["res.users"].length && !targets["hr.employee"].length) {
                return;
            }
            try {
                const res = await orm.call("res.users", "tp_get_avatar_versions", [targets]);
                if (!destroyed) {
                    applyRpcVersionsMap(res);
                }
            } catch {
                // Best-effort hydration; ignore mocked/unready callers
            }
            if (!destroyed && (pendingSeed.partner.size || pendingSeed.user.size || pendingSeed.employee.size)) {
                seedTimer = browser.setTimeout(flushPendingSeed, 60);
            }
        };

        const queueSeedIfUncached = (model, id, tokenHint = "") => {
            const bucket = bucketForModel(model);
            const rid = Number(id);
            if (!bucket || !rid) {
                return;
            }
            const seedKey = `${bucket}:${rid}`;
            if (state.versions[bucket][String(rid)]) {
                return;
            }
            if (parseVersionSeq(tokenHint) >= 0) {
                const strTok = String(tokenHint);
                applyEntityVersion(model, rid, strTok, strTok.endsWith("-0") ? false : null);
                return;
            }
            if (seededKeys.has(seedKey) || pendingSeed[bucket].has(rid)) {
                return;
            }
            if (!orm || typeof orm.call !== "function") {
                return;
            }
            pendingSeed[bucket].add(rid);
            if (!seedTimer) {
                seedTimer = browser.setTimeout(flushPendingSeed, 60);
            }
        };

        const refreshVersions = async (customTargets = null, { force = false } = {}) => {
            if (destroyed || !orm || typeof orm.call !== "function") {
                return {};
            }
            const now = Date.now();
            if (!force && syncPromise) {
                return await syncPromise;
            }
            if (!force && now - lastSyncTs < 1500) {
                return state.versions;
            }
            const targets = customTargets || {
                "res.partner": [
                    ...(user.partnerId ? [user.partnerId] : []),
                    ...trackedIds.partner,
                    ...Object.keys(state.versions.partner).map(Number),
                ].slice(0, 150),
                "res.users": [
                    ...(user.userId ? [user.userId] : []),
                    ...trackedIds.user,
                    ...Object.keys(state.versions.user).map(Number),
                ].slice(0, 150),
                "hr.employee": [
                    ...trackedIds.employee,
                    ...Object.keys(state.versions.employee).map(Number),
                ].slice(0, 150),
            };
            const hasAny =
                targets["res.partner"]?.length ||
                targets["res.users"]?.length ||
                targets["hr.employee"]?.length;
            if (!hasAny) {
                return state.versions;
            }

            const reqSeq = ++activeSyncSeq;
            const run = (async () => {
                try {
                    const res = await orm.call("res.users", "tp_get_avatar_versions", [targets]);
                    if (destroyed || reqSeq !== activeSyncSeq || !res || typeof res !== "object") {
                        return state.versions;
                    }
                    lastSyncTs = Date.now();
                    applyRpcVersionsMap(res);
                } catch {
                    // Best-effort sync; keep last known versions without disturbing active form
                } finally {
                    if (syncPromise === run) {
                        syncPromise = null;
                    }
                }
                return state.versions;
            })();
            syncPromise = run;
            return await run;
        };

        const unsubs = [];
        const cleanupFns = [];
        if (busService && typeof busService.subscribe === "function") {
            const u1 = busService.subscribe("tp.identity/changed", onIdentityChanged);
            if (typeof u1 === "function") {
                unsubs.push(u1);
            }
            const u2 = busService.subscribe("tp.identity/avatar_changed", onAvatarChangedBatch);
            if (typeof u2 === "function") {
                unsubs.push(u2);
            }
            if (typeof busService.addEventListener === "function") {
                const onReconnect = () => refreshVersions(null, { force: true });
                busService.addEventListener("BUS:RECONNECT", onReconnect);
                cleanupFns.push(() => busService.removeEventListener?.("BUS:RECONNECT", onReconnect));
            }
            busService.start?.();
        }

        const win = browser;
        if (win?.addEventListener) {
            const onWake = () => {
                if (typeof document === "undefined" || document.visibilityState !== "hidden") {
                    refreshVersions(null, { force: false });
                }
            };
            win.addEventListener("online", onWake);
            win.addEventListener("focus", onWake);
            cleanupFns.push(() => {
                win.removeEventListener("online", onWake);
                win.removeEventListener("focus", onWake);
            });
            if (typeof document !== "undefined" && document.addEventListener) {
                document.addEventListener("visibilitychange", onWake);
                cleanupFns.push(() => document.removeEventListener("visibilitychange", onWake));
            }
        }

        const getPartnerId = () => user.partnerId || null;
        const getName = () => {
            const partnerId = getPartnerId();
            if (partnerId && state.overridePartnerId === partnerId && state.overrideName) {
                return state.overrideName;
            }
            return String(user.name || user.login || "").trim();
        };
        const getWriteDate = () => {
            const partnerId = getPartnerId();
            if (partnerId && state.overridePartnerId === partnerId && state.overrideWriteDate) {
                return state.overrideWriteDate;
            }
            return user.writeDate || "";
        };
        const getSelfVersion = () => {
            const partnerId = getPartnerId();
            const bucketVer = partnerId ? state.versions.partner[String(partnerId)]?.version : "";
            return bucketVer || state.overrideVersion || "";
        };

        const getEntityInfo = (model, id) => {
            const bucket = bucketForModel(model);
            const rid = Number(id);
            if (!bucket || !rid) {
                return null;
            }
            trackEntity(model, rid);
            return state.versions[bucket][String(rid)] || null;
        };

        const getVersion = (model, id) => {
            return getEntityInfo(model, id)?.version || "";
        };

        const hasImage = (model, id) => {
            const info = getEntityInfo(model, id);
            return info && info.hasImage !== null && info.hasImage !== undefined ? Boolean(info.hasImage) : null;
        };

        const versionedUrl = (urlOrModel, idOrFallback = null, fieldName = "avatar_128", serverUnique = "") => {
            // Read reactive sequence so callers inside Owl components re-evaluate cleanly on bus update
            void state.versionSeq;
            if (!urlOrModel) {
                return "";
            }
            if (typeof idOrFallback === "number" || (typeof idOrFallback === "string" && /^\d+$/.test(idOrFallback) && AVATAR_MODELS.has(urlOrModel))) {
                const model = String(urlOrModel);
                const rid = Number(idOrFallback);
                if (!rid) {
                    return "";
                }
                const liveVer = getVersion(model, rid);
                if (!liveVer) {
                    queueSeedIfUncached(model, rid, serverUnique);
                }
                const unique = liveVer || (serverUnique ? String(serverUnique) : "");
                return imageUrl(model, rid, fieldName || "avatar_128", unique ? { unique } : {});
            }
            const rawUrl = String(urlOrModel);
            const parsed = parseAvatarUrlInfo(rawUrl);
            if (!parsed) {
                return rawUrl;
            }
            const liveVer = getVersion(parsed.model, parsed.id);
            const currentUnique = parsed.urlObj.searchParams.get("unique") || parsed.urlObj.searchParams.get("v") || "";
            if (!liveVer) {
                queueSeedIfUncached(parsed.model, parsed.id, currentUnique);
            }
            const nextUnique = liveVer || currentUnique;
            if (!nextUnique) {
                return rawUrl;
            }
            if (parsed.urlObj.pathname === "/web/image") {
                parsed.urlObj.searchParams.set("unique", nextUnique);
                return `${parsed.urlObj.pathname}${parsed.urlObj.search}`;
            }
            const extra = {};
            for (const [k, v] of parsed.urlObj.searchParams.entries()) {
                if (k !== "unique" && k !== "v") {
                    extra[k] = v;
                }
            }
            return imageUrl(parsed.model, parsed.id, parsed.field, { ...extra, unique: nextUnique });
        };

        return {
            state,
            get partnerId() {
                return getPartnerId();
            },
            get name() {
                return getName();
            },
            get initials() {
                return computeInitials(getName());
            },
            get avatarUrl() {
                void state.versionSeq;
                const partnerId = getPartnerId();
                const unique = cacheBuster(getWriteDate(), state.revision, getSelfVersion());
                if (!partnerId) {
                    return "";
                }
                const info = state.versions.partner[String(partnerId)];
                if (info && info.hasImage === false) {
                    return "";
                }
                if (state.avatarFailed && state.failedVersion === String(unique || "")) {
                    return "";
                }
                return imageUrl("res.partner", partnerId, "avatar_128", unique ? { unique } : {});
            },
            get avatarFailed() {
                const unique = cacheBuster(getWriteDate(), state.revision, getSelfVersion());
                return Boolean(state.avatarFailed && state.failedVersion === String(unique || ""));
            },
            get loggingOut() {
                return state.loggingOut;
            },
            getVersion,
            getEntityInfo,
            hasImage,
            versionedUrl,
            isEntityFailed(model, id) {
                const ver = getVersion(model, id);
                return Boolean(state.failedUrls[`${model}:${id}`] && state.failedUrls[`${model}:${id}`] === String(ver || ""));
            },
            markEntityFailed(model, id, ev) {
                const ver = String(getVersion(model, id) || "");
                const src = ev?.target?.getAttribute?.("src") || "";
                if (src && ver && !src.includes(encodeURIComponent(ver)) && !src.includes(ver)) {
                    return;
                }
                state.failedUrls[`${model}:${id}`] = ver;
            },
            resetEntityFailure(model, id) {
                delete state.failedUrls[`${model}:${id}`];
            },
            markAvatarFailed(ev) {
                const unique = String(cacheBuster(getWriteDate(), state.revision, getSelfVersion()) || "");
                const src = ev?.target?.getAttribute?.("src") || "";
                if (src && unique && !src.includes(encodeURIComponent(unique)) && !src.includes(unique)) {
                    // Ignore late load error from a previous avatar version after newer URL took effect
                    return;
                }
                state.failedVersion = unique;
                state.avatarFailed = true;
            },
            resetAvatarFailure() {
                state.avatarFailed = false;
                state.failedVersion = "";
            },
            notifyLocalAvatarUpdate(payload) {
                if (!payload || !payload.version) {
                    return;
                }
                const userIds = Array.isArray(payload.user_ids)
                    ? payload.user_ids
                    : payload.user_id
                      ? [payload.user_id]
                      : [];
                applyAvatarItems([
                    {
                        partner_id: Number(payload.partner_id || 0),
                        employee_id: Number(payload.employee_id || 0),
                        user_ids: userIds,
                        version: String(payload.version),
                        has_image:
                            payload.has_image !== undefined
                                ? Boolean(payload.has_image)
                                : !String(payload.version).endsWith("-0"),
                    },
                ]);
            },
            onAvatarChange(cb) {
                if (typeof cb !== "function") {
                    return () => {};
                }
                changeListeners.add(cb);
                return () => changeListeners.delete(cb);
            },
            async refreshVersions(targets = null, opts = { force: false }) {
                return await refreshVersions(targets, opts);
            },
            async refreshCurrent() {
                return await refreshVersions(null, { force: true });
            },
            async openPersonalProfile() {
                return await openPersonalProfileAction(env);
            },
            async logout() {
                if (state.loggingOut) {
                    return false;
                }
                state.loggingOut = true;
                try {
                    return await performNativeLogout({
                        notification: env.services.notification,
                        pwa: env.services.pwa,
                    });
                } finally {
                    state.loggingOut = false;
                }
            },
            destroy() {
                destroyed = true;
                if (seedTimer) {
                    browser.clearTimeout(seedTimer);
                    seedTimer = null;
                }
                for (const fn of [...unsubs, ...cleanupFns]) {
                    try {
                        fn();
                    } catch {
                        // ignore cleanup errors
                    }
                }
                unsubs.length = 0;
                cleanupFns.length = 0;
                changeListeners.clear();
            },
        };
    },
};

registry.category("services").add("tp_identity", tpIdentityService);
