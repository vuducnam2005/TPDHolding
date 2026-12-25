// Invoked by TestAuditUiHttp; temporary session cookies are deleted by its caller.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

function loadPlaywright() {
    const candidates = [
        path.resolve(__dirname, "../../frontend/node_modules/playwright"),
        path.resolve(__dirname, "../../frontend/node_modules/playwright-core"),
        process.env.TP_PLAYWRIGHT_PATH,
        process.env.APPDATA &&
            path.join(process.env.APPDATA, "npm/node_modules/@playwright/cli/node_modules/playwright-core"),
    ].filter(Boolean);
    for (const candidate of candidates) {
        if (fs.existsSync(candidate)) {
            return require(candidate);
        }
    }
    return require("playwright");
}

const { chromium } = loadPlaywright();

async function launchBrowser() {
    for (const opts of [
        { headless: true },
        { headless: true, channel: "msedge" },
        { headless: true, channel: "chrome" },
    ]) {
        try {
            return await chromium.launch(opts);
        } catch (err) {
            if (!String(err?.message || err).includes("Executable")) {
                throw err;
            }
        }
    }
    return chromium.launch({ headless: true, channel: "msedge" });
}

async function run() {
    const f = JSON.parse(fs.readFileSync(process.env.TP_AUDIT_UI_FIXTURE, "utf8"));
    const browser = await launchBrowser();
    const pageErrors = [];
    const consoleErrors = [];
    try {
        const context = await browser.newContext({
            locale: "vi-VN",
            viewport: { width: 1440, height: 900 },
        });
        if (f.cookies?.length) {
            await context.addCookies(f.cookies);
        }
        const page = await context.newPage();
        page.setDefaultTimeout(120000);
        page.on("pageerror", (e) => pageErrors.push(String(e?.message || e)));
        page.on("response", (resp) => {
            if (resp.status() >= 400) {
                consoleErrors.push(`HTTP ${resp.status()} ${resp.url()}`);
            }
        });
        page.on("console", (msg) => {
            if (msg.type() === "error") {
                consoleErrors.push(msg.text());
            }
        });

        try {
            if (!f.cookies?.length && f.login && f.password) {
                await page.goto(`${f.base}/dang-nhap`, { waitUntil: "domcontentloaded", timeout: 120000 });
                await page.locator('input[name="login"]').fill(f.login);
                await page.locator('input[name="password"]').fill(f.password);
                await page.locator('button[type="submit"]').click();
                await page.waitForURL((u) => !u.pathname.includes("/dang-nhap"), { timeout: 120000 });
            }

            // 1. Desktop list view (1440x900)
            await page.goto(`${f.base}/app/nhan-su/nhat-ky-ho-so`, { waitUntil: "domcontentloaded", timeout: 120000 });
            await page.locator(".o_tp_hr_table.o_tp_hr_audit_list .o_list_table").waitFor({ timeout: 120000 });
        await page.locator(".o_tp_hr_audit_list tbody tr.o_data_row").first().waitFor({ timeout: 30000 });

        const cpText = await page.locator(".o_control_panel").innerText();
        assert(cpText.includes("Nhật ký hồ sơ"), `Missing page title in control panel: ${cpText}`);
        const firstTimeText = (
            await page.locator(".o_tp_hr_audit_list tbody td[name='time_display']").first().innerText()
        ).trim();
        assert.match(firstTimeText, /^\d{2}\/\d{2}\/\d{4} \d{2}:\d{2}$/, `Expected DD/MM/YYYY HH:mm, got ${firstTimeText}`);

        const metrics = await page.evaluate(() => {
            const table = document.querySelector(".o_tp_hr_audit_list .o_list_table");
            const headers = Array.from(table.querySelectorAll("thead th"))
                .map((th) => ({
                    name: th.dataset.name || "",
                    text: th.innerText.trim(),
                    width: Math.round(th.getBoundingClientRect().width),
                    height: Math.round(th.getBoundingClientRect().height),
                }))
                .filter((h) => h.text);
            const badges = Array.from(table.querySelectorAll("tbody td[name='action'] .badge"))
                .slice(0, 12)
                .map((b) => ({
                    text: b.innerText.trim(),
                    clientW: b.clientWidth,
                    scrollW: b.scrollWidth,
                }));
            const actors = Array.from(table.querySelectorAll("tbody td[name='actor_name']"))
                .slice(0, 8)
                .map((td) => ({
                    text: td.innerText.trim(),
                    clientW: td.clientWidth,
                    scrollW: td.scrollWidth,
                }));
            const theadBottom = table.querySelector("thead").getBoundingClientRect().bottom;
            const firstRowTop = table.querySelector("tbody tr.o_data_row").getBoundingClientRect().top;
            const renderer = document.querySelector(".o_tp_hr_audit_list .o_list_renderer");
            return {
                headers,
                badges,
                actors,
                theadBottom: Math.round(theadBottom),
                firstRowTop: Math.round(firstRowTop),
                docOverflow: document.documentElement.scrollWidth - window.innerWidth,
                rendererOverflow: renderer ? renderer.scrollWidth - renderer.clientWidth : 0,
            };
        });

        const headerTexts = metrics.headers.map((h) => h.text);
        assert.deepEqual(
            headerTexts,
            ["Thời gian", "Thao tác", "Mã NV", "Nhân viên", "Chi tiết chỉnh sửa", "Người thực hiện"],
            `Unexpected visible columns: ${JSON.stringify(headerTexts)}`
        );
        for (const h of metrics.headers) {
            assert(h.height <= 54, `Header wrapped vertically: ${JSON.stringify(h)}`);
        }
        for (const b of metrics.badges) {
            assert(b.scrollW <= b.clientW + 2, `Badge truncated: ${JSON.stringify(b)}`);
        }
        assert(metrics.firstRowTop >= metrics.theadBottom - 1, "First row clipped under sticky thead");
        assert(metrics.docOverflow <= 0, `Desktop horizontal overflow: ${metrics.docOverflow}`);
        assert(metrics.rendererOverflow <= 0, `Table scrollport horizontal overflow: ${metrics.rendererOverflow}`);

        const avatarStats = await page.evaluate(() => {
            const personAvatars = Array.from(document.querySelectorAll(".o_tp_hr_audit_list tbody .o_tp_ant_person_cell .o_tp_ant_avatar"));
            const actorAvatars = Array.from(document.querySelectorAll(".o_tp_hr_audit_list tbody .o_tp_ant_actor_cell .o_tp_ant_avatar"));
            const imgs = Array.from(document.querySelectorAll(".o_tp_hr_audit_list tbody .o_tp_ant_avatar img"));
            const brokenImgs = imgs.filter((img) => img.complete && img.naturalWidth === 0).map((img) => img.src);
            const specificDiffs = document.querySelectorAll(".o_tp_hr_audit_list tbody .o_tp_ant_chg_new").length;
            const nonFlexAvatars = [...personAvatars, ...actorAvatars]
                .slice(0, 10)
                .map((el) => getComputedStyle(el).display)
                .filter((d) => d !== "flex" && d !== "inline-flex");
            return {
                personAvatarCount: personAvatars.length,
                actorAvatarCount: actorAvatars.length,
                imgCount: imgs.length,
                brokenImgs,
                specificDiffs,
                nonFlexAvatars,
            };
        });
        assert(avatarStats.personAvatarCount > 0, "Expected employee avatars in outer audit table");
        assert(avatarStats.actorAvatarCount > 0, "Expected actor avatars in outer audit table");
        assert.equal(avatarStats.brokenImgs.length, 0, `Broken avatar images: ${JSON.stringify(avatarStats.brokenImgs)}`);
        assert.equal(avatarStats.nonFlexAvatars.length, 0, `Avatar lost flex centering: ${JSON.stringify(avatarStats.nonFlexAvatars)}`);
        assert(avatarStats.specificDiffs > 0, "Expected specific new-value pills in Chi tiết chỉnh sửa column");
        console.log("AVATAR_STATS:", JSON.stringify(avatarStats));

        if (f.editedEmployeeName) {
            const matchingRows = await page
                .locator(".o_tp_hr_audit_list tbody tr.o_data_row")
                .filter({ hasText: f.editedEmployeeName })
                .count();
            assert.equal(matchingRows, 1, `Expected 1 audit row for ${f.editedEmployeeName}, saw ${matchingRows}`);
        }

        await page.screenshot({ path: path.join(f.output, "audit-list-desktop.png") });
        if (avatarStats.imgCount > 0) {
            await page.evaluate(() => {
                const firstImgRow = document.querySelector(".o_tp_hr_audit_list tbody .o_tp_ant_avatar img")?.closest("tr");
                firstImgRow?.scrollIntoView({ block: "center" });
            });
            await page.waitForTimeout(300);
            await page.screenshot({ path: path.join(f.output, "audit-list-photos-desktop.png") });
            await page.evaluate(() => {
                const scroller = document.querySelector(".o_tp_hr_audit_list .o_list_renderer");
                if (scroller) scroller.scrollTop = 0;
            });
        }

        // 2. Desktop detail view (Ant Design Hero Avatar + Metadata + Before/After diff table, zero raw JSON)
        const targetRow = f.editedEmployeeName
            ? page.locator(".o_tp_hr_audit_list tbody tr.o_data_row").filter({ hasText: f.editedEmployeeName }).first()
            : page.locator(".o_tp_hr_audit_list tbody tr.o_data_row").first();
        await targetRow.locator("td[name='person_display'], td[name='employee_code']").first().click();
        await page.locator(".o_form_view.o_tp_hr_audit_form .o_tp_ant_hero .o_tp_ant_avatar").waitFor({ timeout: 30000 });
        await page
            .locator(".o_tp_hr_audit_form .o_tp_ant_diff_table, .o_tp_hr_audit_form .o_tp_ant_diff_empty")
            .first()
            .waitFor({ timeout: 15000 });
        const detailChecks = await page.evaluate(() => {
            const sheetText = document.querySelector(".o_tp_hr_audit_form .o_form_sheet")?.innerText || "";
            const hasRawDetails = Boolean(document.querySelector(".o_tp_hr_audit_form details"));
            return {
                hasRawDetails,
                hasRawJson: sheetText.includes('"model"') || sheetText.includes("Dữ liệu kỹ thuật"),
                hasSourceCode: sheetText.includes("Mã chấm công"),
            };
        });
        assert.equal(detailChecks.hasRawDetails, false, "Detail form must not render technical <details> block");
        assert.equal(detailChecks.hasRawJson, false, "Detail form must not leak raw JSON snapshot");
        assert.equal(detailChecks.hasSourceCode, false, "Detail form must not display technical Mã chấm công");
        await page.screenshot({ path: path.join(f.output, "audit-detail-desktop.png") });

        // 3. Mobile viewport (390x844)
        await page.setViewportSize({ width: 390, height: 844 });
        await page.goto(`${f.base}/app/nhan-su/nhat-ky-ho-so`, { waitUntil: "domcontentloaded" });
        await page.locator(".o_tp_hr_table.o_tp_hr_audit_list .o_list_table").waitFor({ timeout: 30000 });
        await page.waitForTimeout(400);
        const mobileOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        assert(mobileOverflow <= 0, `Mobile horizontal overflow: ${mobileOverflow}`);
        await page.screenshot({ path: path.join(f.output, "audit-list-mobile.png") });

        assert.equal(pageErrors.length, 0, `Page errors: ${pageErrors.join("; ")}`);
        assert.equal(consoleErrors.length, 0, `Console errors: ${consoleErrors.join("; ")}`);
        console.log("HR_AUDIT_UI_BROWSER_OK");
        } catch (innerErr) {
            console.error("CURRENT_URL:", page.url());
            console.error("BODY_TEXT_SAMPLE:", (await page.locator("body").innerText().catch(() => "")).slice(0, 600));
            console.error("PAGE_ERRORS:", pageErrors);
            console.error("CONSOLE_ERRORS:", consoleErrors);
            await page.screenshot({ path: path.join(f.output, "audit-error-debug.png") }).catch(() => {});
            throw innerErr;
        }
    } finally {
        await browser.close();
    }
}

run().catch((err) => {
    console.error(err);
    process.exit(1);
});
