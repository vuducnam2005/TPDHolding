# Nghiệm thu `SUBSIDIARY-ORG-001` — Phân hệ "Công ty con" & Tách bạch cơ cấu phòng ban / nhân sự Công ty mẹ – Công ty con

- **Mã nhiệm vụ:** `SUBSIDIARY-ORG-001`
- **Mã thay đổi:** `CHG-20261228-003` (triển khai lõi), `CHG-20261228-004` (guard `env.su` & kiểm trùng tên Công ty mẹ), `CHG-20261228-005` (fix biểu thức QWeb OWL 3), `CHG-20261228-006` (biên nhận phát hành DEV & Production)
- **Phạm vi addon:** `tp_organization 20.0.3.0.0`, `tp_hr_workspace 20.0.2.0.0`, `tp_hr_attendance 20.0.6.1.0`, `tp_web_home 20.0.5.4.3`, `tp_branding 20.0.2.15.2`, `tp_personal_tools 20.0.3.2.1`, `tp_digital_office 20.0.2.4.6`.
- **Trạng thái:** **`DEPLOYED_AND_VERIFIED_LIVE`** trên DEV (`http://127.0.0.1:8079`, `dev-e020bb69`) và Production (**`https://tpdholding.vn`**, tag `rel-20261228-002`, commit `e020bb695491171827010584ce2e8ee95349ce63`, ủy quyền `USER-STANDING-20261208-TPD-AUTO`).

## 1. Kiến trúc dữ liệu & Nguyên tắc bảo toàn hệ sinh thái

1. **Không tách vỡ `res.company` kỹ thuật:** giữ nguyên 1 `res.company` (`Công ty cổ phần Tấn Phát`) để bảo toàn 100% dải mã `TP001..TP999`, luồng đồng bộ chấm công Tấn Phát (`tp_hr_attendance`, `tp-device-gateway`, `tp_request`) và các `ir.rule` liên phòng ban.
2. **Model mới `tp.subsidiary` (`tp_cong_ty_con`):** lưu danh mục Công ty con (`name`, `code` duy nhất theo `company_id`, `legal_name`, `tax_code`, `address`, `phone`, `email`, `director_employee_id`, `color`, `sequence`, `notes`, `active`), chặn xóa vật lý khi còn phòng ban/nhân sự liên kết (`UserError`), quyền đọc `base.group_user` và quyền ghi chỉ `hr.group_hr_manager` / Admin.
3. **Liên kết tường minh trên `hr.department`, `hr.employee`, `hr.employee.public`:**
   - `hr.department.tp_subsidiary_id` (`False` = phòng ban Công ty mẹ; giá trị cụ thể = phòng ban Công ty con), ràng buộc cha–con cùng đơn vị (`ValidationError`), tự kế thừa `tp_subsidiary_id` khi tạo phòng ban con, cho phép trùng tên phòng ban hợp lệ giữa các đơn vị khác nhau.
   - `hr.employee.tp_subsidiary_id` và `hr.employee.public.tp_subsidiary_id` (stored column tự expose vào view `hr_employee_public`), tự đồng bộ theo `department_id.tp_subsidiary_id` và kiểm nhất quán `@api.constrains`.
4. **Migration idempotent (`tp_organization/migrations/20.0.3.0.0/post-migrate.py`):**
   - Khôi phục `res.company.name = 'Công ty cổ phần Tấn Phát'` nếu từng bị ghi đè nhầm bằng tên công ty con (có kiểm tránh đụng `res_company_name_uniq`).
   - Khởi tạo 3 công ty con chuẩn: **`XN22.12`**, **`Công nghệ`** *(chuẩn hóa từ `TADIC`)*, **`TACICO`**.
   - Tách toàn bộ cây phòng ban `XN22.12` (5 bộ phận, 44 nhân sự) ra khỏi phòng vỏ `XN22.12` (gỡ tiền tố `"XN22.12 / "` khỏi `complete_name`, lưu trữ phòng vỏ cũ), chuyển sạch `TADIC` → `Bộ phận Công nghệ` (`Công nghệ`) và `TACICO` → `Bộ phận TACICO` (`TACICO`), gán Giám đốc tương ứng.

## 2. Giao diện & Liên thông phân hệ

- **Màn hình mới `Tổ chức › Công ty con` (`/app/nhan-su/cong-ty-con`):** Header Công ty mẹ + KPI hệ sinh thái + lưới thẻ & bảng Công ty con + nút thao tác nhanh 1 chạm (*Nhân sự* / *Phòng ban* / *Sơ đồ tổ chức* / *Chi tiết*) + hộp thoại `+ Thêm công ty con` dùng `InlineErrors` + `saveError` (`0` toast `danger`).
- **Thanh chuyển phạm vi đơn vị (`TpHrUnitScopeBar`):** hiển thị trên *Danh sách nhân viên*, *Hồ sơ cần bổ sung*, *Nhân viên lưu trữ*, *Chưa có tài khoản*, *Phòng ban và đơn vị*, *Tổng quan Nhân sự* và *Sơ đồ tổ chức và quản lý*. Mặc định chọn **`Công ty cổ phần Tấn Phát`** (`tp_subsidiary_id = False`), giữ nguyên tab đơn vị khi `Xóa bộ lọc`, tự lọc dropdown Phòng ban theo đơn vị, tự điền `default_tp_subsidiary_id` khi thêm mới, và hiển thị badge `Đơn vị` + nhãn ghép khi ở tab `Toàn hệ sinh thái`.
- **Chấm công & Bộ chọn Họp / Thông báo:** bổ sung bộ lọc `Đơn vị` (mặc định `Tất cả hệ sinh thái`) trên *Bảng chấm công*, *Tổng quan chấm công* & xuất Excel công; hiển thị tên phòng ban kèm đơn vị (`XN22.12 · Bộ phận Văn phòng`, `Công nghệ · Bộ phận Công nghệ`, `TACICO · Bộ phận TACICO`) trên bộ chọn mời họp và gửi thông báo.

## 3. Kiểm chứng tự động, Đối soát Migration & Biên nhận Phát hành

### 3.1. Kiểm tra tĩnh & Kiểm thử tự động Backend (Odoo)
- **Kiểm tra tĩnh:** `git diff --check` OK; `py_compile` (`29/29` file); `ruff --select E9,F,B` (`0` lỗi mới); `XML` parse (`12/12`); `node --check` (`16/16`); `BRAND_ROUTES_PARITY_OK` (`169` tuyến khớp Python/JS); Node pure unit tests cho `employee_reorder_rules.js` & `department_reorder_rules.js` PASS; kiểm tra `libsass` (`unquote("min(...)")`) đạt `0` lỗi biên dịch.
- **Diễn tập Migration 2 lần liên tiếp trên bản sao 1:1 Production (`tp_tanphat_review`, DEV `127.0.0.1:8079`):**
  - Lần 1 (trong nâng cấp `deploy-dev`): tách sạch `83` nhân sự & `15` phòng ban active + lưu trữ `1` phòng vỏ `XN22.12` (`id=36`), khôi phục `res_company #1 = Công ty cổ phần Tấn Phát`.
  - Lần 2 (chạy trực tiếp `_tp_run_subsidiary_migration()`): xác nhận idempotent tuyệt đối (`migrated_depts=0, migrated_emps=0, archived_shells=0, synced_extra=0`).
- **Bộ kiểm thử tự động Odoo (`--test-tags` trên `tp_tanphat_review`, commit `e020bb695`):** **`35/35 PASS` (`0 failed, 0 errors`)**:
  - `tp_branding`: `TestBrandUrls` (`15` tests) — PASS (gồm 2 route mới `/app/nhan-su/cong-ty-con`, `/app/nhan-su/cong-ty-con/danh-muc`).
  - `tp_organization`: `TestSubsidiaryOrg` (`4` sub-tests) — PASS (ràng buộc cha–con cùng đơn vị, trùng tên khác đơn vị, chặn xóa vật lý khi còn dữ liệu, bảo toàn mã `TP...` & quyền `hr.employee.public`, idempotent migration).
  - `tp_hr_workspace`: `TestHrWorkspace`, `TestTpHrOrgChart`, `TestSubsidiaryWorkspace`, `TestTableFilterHr` (`28` sub-tests) — PASS (mặc định Công ty mẹ, lọc từng công ty con, giữ phạm vi khi xóa bộ lọc, 3 chế độ Sơ đồ tổ chức, `env.su` & `base.group_user` không lộ PII).

### 3.2. Kiểm thử trình duyệt Playwright Đa khung hình trên DEV (`http://127.0.0.1:8079`)
- **Phạm vi:** `5` độ phân giải (`1920×1080`, `1366×768`, `1280×800`, `768×1024`, `390×844`) × `2` vai trò:
  - **Admin / Quản lý HR (`qa.sub001.admin`):** kiểm tra `6` tuyến (`/app/nhan-su/cong-ty-con`, `/app/nhan-su/nhan-vien`, `/app/nhan-su/phong-ban`, `/app/nhan-su/so-do-quan-ly`, `/app/nhan-su/tong-quan`, `/app/cham-cong/bang-cong`), tương tác chuyển tab Công ty mẹ / `XN22.12` / `Công nghệ` / `TACICO` / Toàn hệ sinh thái, mở hộp thoại `+ Thêm công ty con` kiểm tra `InlineErrors`, kiểm tra bộ lọc `Đơn vị` trên Bảng chấm công.
  - **Nhân viên thường (`qa.sub001.staff`, `base.group_user`):** kiểm tra `3` tuyến (`/app/nhan-su/cong-ty-con`, `/app/nhan-su/so-do-quan-ly`, `/app/nhan-su/danh-ba`) đọc mượt qua `hr.employee.public`, ẩn nút `+ Thêm công ty con` và không lộ thông tin nhạy cảm.
- **Kết quả:** **`27/27 PASS`** (`PLAYWRIGHT_EXIT=0`, `pageErrors=0`, `consoleErrors=0`, `httpErrors=0`, `overflowFails=0`, `badgeFails=0`, `overlapFails=0`, `dangerToasts=0`); đã nghiệm thu trực quan `8` ảnh chụp màn hình desktop `1920×1080` và mobile `390×844`. Đã thu hồi sạch 2 tài khoản QA tạm (`qa.sub001.admin` #122, `qa.sub001.staff` #123) sau kiểm thử.

### 3.3. Đối soát Migration Thực tế trên Production (`https://tpdholding.vn`, `tp_tanphat_dev`)

| Chỉ tiêu dữ liệu | Trước phát hành (`PRE`) | Sau phát hành (`POST`) | Đối chiếu |
| --- | --- | --- | --- |
| `res_company` #1 | `XN22.12` *(bị ghi đè trước đó)* | `Công ty cổ phần Tấn Phát` | Đã khôi phục chuẩn |
| `tp_cong_ty_con` (active) | *(chưa tồn tại)* | **`3`** (`XN22.12`, `Công nghệ`, `TACICO`) | Khởi tạo chuẩn |
| Tổng `hr_department` active | `16` *(trộn lẫn)* | **`15` active + `1` vỏ lưu trữ** (`id=36 XN22.12`) | Tách sạch 100% |
| Tổng `hr_employee` active / archived | `83` / `0` | **`83` / `0`** | `PRE == POST` (0 mất mát) |
| Nhân sự có mã `TP...` | `83` (`100%`) | **`83` (`100%`)** | Bảo toàn 100% |
| Tài khoản nội bộ `res_users` active | `45` | **`45`** | `PRE == POST` |
| Dữ liệu ngày công `tp_cham_cong_ngay` | `2,076` | **`2,076`** | `PRE == POST` |
| Yêu cầu phê duyệt `tp_yeu_cau` | `57` | **`57`** | `PRE == POST` |
| Lịch họp & công tác `calendar_event` active | `5` | **`5`** | `PRE == POST` |

**Phân bổ cơ cấu sau tách bạch trên Production (`tp_tanphat_dev`):**

| Đơn vị | Loại | Giám đốc gắn kết | Số phòng ban active | Số nhân sự (mã `TP...`) | Danh sách phòng ban / bộ phận |
| --- | --- | --- | ---: | ---: | --- |
| **Công ty cổ phần Tấn Phát** | Công ty mẹ (`tp_subsidiary_id = NULL`) | *(Ban Giám đốc Công ty mẹ)* | **8** | **34** (`34`) | `Ban Giám đốc`, `Phòng Kinh doanh`, `Ban Quản trị-Tài chính-KT`, `Phòng BIM-QC`, `Phòng Kỹ Thuật`, `Phòng Thiết kế`, `Văn Phòng`, `Phòng Thiết kế ảo` |
| **XN22.12** | Công ty con (`id=1`, `code=XN22.12`) | Phạm Tùng Việt (`#86`) | **5** | **44** (`44`) | `Bộ phận Văn phòng`, `PX Sản xuất`, `Tổ Bốc xếp`, `Bộ phận Khoán sản phẩm`, `Tổ Đốt lò` *(không còn tiền tố `"XN22.12 / "`)* |
| **Công nghệ** | Công ty con (`id=2`, `code=CONG_NGHE`) | Nguyễn Văn Thuận (`#35`) | **1** | **4** (`4`) | `Bộ phận Công nghệ` *(chuẩn hóa từ `TADIC`)* |
| **TACICO** | Công ty con (`id=3`, `code=TACICO`) | Nguyễn Công Quang (`#49`, kiêm nhiệm) | **1** | **1** (`1`) | `Bộ phận TACICO` |
| **Tổng cộng hệ sinh thái** | **1 Công ty mẹ + 3 Công ty con** | — | **15** | **83** (`83`) | *(Phòng vỏ cũ `id=36 XN22.12` đã `active=false`)* |

### 3.4. Biên nhận Phát hành DEV & Production (`rel-20261228-002`)
- **Commit phát hành:** `e020bb695491171827010584ce2e8ee95349ce63` (đã đồng bộ `origin/dev` và `origin/main`).
- **Release Tag:** `rel-20261228-002` (ủy quyền: `USER-STANDING-20261208-TPD-AUTO`).
- **DEV (`http://127.0.0.1:8079`):** `dev-e020bb69`, DB `tp_tanphat_review` sao chép 1:1 Production (đã neutralize).
- **Sao lưu Production tự động trước nâng cấp (`2026-12-28T08:10:29.6460433Z`):**
  - Thư mục: `C:\TANPHAT-backups\prod-env\20261228T151002` (`pause_seconds=23.97`)
  - Database dump: `10,972,570` bytes, `16,735` TOC lines, `dump_sha256 = 04625B5FA2E84D229AEF780462493D72E4FCEE465ACC8064CE103887EDFC9F80`
  - Filestore: `filestore_sha256 = 54370A97BE18ECB98298B30167F88AB5E89588CEFF3769476136E9D7C9C8F704`
- **Container Production:** `tanphat-one-prod:rel-20261228-002` (`sha256:65a7955fbb726b450689f0f39f0ed48dce76be72a2679fb47ccef8b06b862c7c`, `Status=running`, `Restarts=0`).
- **Hậu kiểm công khai `https://tpdholding.vn`:**
  - `/web/health`: `HTTP 200`, `X-TP-Env: production`, `X-TP-Release: e020bb69`.
  - `/dang-nhap`: `HTTP 200` (`10,525` B); `/app/nhan-su/cong-ty-con`, `/app/nhan-su/nhan-vien`, `/app/nhan-su/phong-ban`, `/app/nhan-su/so-do-quan-ly`: `HTTP 303` → `/dang-nhap?redirect=...`.
  - `scripts/verify_public_urls.py --base-url https://tpdholding.vn`: **`100% PASS`**.
  - Asset công khai: CSS `/web/assets/4d62535/web.assets_web.min.css` (`HTTP 200`, `2,445,184` B, `has_scope=True`, `has_hub=True`, `has_badge=True`); JS `/web/assets/2dfb591/web.assets_web.min.js` (`HTTP 200`, `11,383,169` B, `has_scope=True`, `has_hub=True`, `has_route=True`).
  - Log container Production sau khởi động: `PROD_LOG_ERRORS=0`.
- **Trạng thái hạ tầng bảo vệ (kiểm tra chỉ đọc trước & sau):**
  - `tp-9router`: `Status=running`, `StartedAt=2026-12-21T02:10:28.094855964Z`, `RestartCount=0`.
  - `tp-device-gateway`: `Status=running`, `StartedAt=2026-12-21T02:10:28.089766672Z`, `RestartCount=0`.
  - Laptop `9router` (`http://localhost:20128/`): `HTTP 307` trước & sau.
  - `server-pc` Hyper-V `vmms`: `Running`; `Get-VM -Name admin`: `"Hyper-V was unable to find a virtual machine with name 'admin'"` trước & sau (không đụng Hyper-V/VPS).
  - Ổ đĩa `server-pc`: `C:` `8.6 GB → 7.8 GB`; `D:` `27.52 GB` giữ nguyên.
- **Lệnh Rollback (nếu cần):** `scripts/tp_env_ctl.ps1 rollback -Target prod -Mode app -ToRelease rel-20261228-001`.
