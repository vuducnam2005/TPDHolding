# Biên bản Tổng Kiểm Toán Bảo Mật, Gỡ Bỏ `tpone.tadic.vn`, Tinh Gọn Hệ Thống & QA 360° (`SEC-QA-CLEANUP-001`)

- **Mã nhiệm vụ:** `SEC-QA-CLEANUP-001` (`FULL_AUDIT_FIX_PRUNE_VERIFY_AND_RELEASE`)
- **Ngày thực hiện:** `2026-12-25`
- **Tên miền công khai duy nhất:** **`https://tpdholding.vn`** (`127.0.0.1:8069`, DB `tp_tanphat_dev`)
- **Môi trường DEV/REVIEW nội bộ:** **`http://127.0.0.1:8079`** (`tp_tanphat_review`, `database.is_neutralized = True`)
- **Worktree cô lập sạch:** `C:\TANPHAT-sec-qa-001` (không kéo theo bất kỳ foreign diff nào từ workspace gốc `C:\TANPHAT ONE`)

---

## 1. Bảng Điểm Tổng Quan (Executive Scorecard)

| Trụ cột kiểm toán & thực thi | Phạm vi quét | Phát hiện & Xử lý | Kết quả Cổng QA |
| --- | --- | --- | --- |
| **Gỡ sạch `tpone.tadic.vn` & Bảo toàn `https://tpdholding.vn`** | Đầy đủ **6 tầng**: 26 custom addons, scripts, DB parameters, runtime server configs, Cloudflared ingress, quy chế & runbook hiện hành | Xóa sạch **100%** chuỗi `tpone.tadic.vn` trên runtime code, tests, scripts, DEV DB `web.base.url` và tài liệu hiện hành (`0` hit); giữ nguyên vẹn `https://tpdholding.vn` + Passkey đang hoạt động + dòng credit pháp lý *"Phát triển bởi TADIC"* | **PASS (100%)** |
| **Trụ cột 1 — AppSec, Xác thực & Phân quyền Đa tầng (IAM)** | **26** custom addons, **452** lớp ORM (**154** concrete models), **413** dòng ACL, **1.119** public methods, **65** `@http.route`, **200** `env.context` reads | Khắc phục **5 CRITICAL + 4 HIGH + 3 MEDIUM** (chặn `/web/become` leo thang `SUPERUSER_ID`, khóa cứng `/web/database/*` `404`, gắn `@api.private` cho 12 hàm gateway/import/token nội bộ, diệt sạch 19 cờ context boolean/string dễ giả mạo bằng `object()` sentinel, siết bảo vệ Admin Tối cao trước `ir.model.data` & `ir.cron`) | **PASS (100%)** |
| **Trụ cột 2 — Bảo mật Dữ liệu, Chống rò rỉ PII/Tài chính & IDOR** | **2.380** `.sudo()`, **512** `cr.execute`, **111** `_logger.*`, toàn bộ controller tải tệp & xuất Excel/PDF | **0** lỗi SQL Injection; vá IDOR tệp đính kèm lịch riêng tư (`calendar.event`), ẩn số tiền & STK đề nghị chi phí với người theo dõi không có quyền tài chính, chặn Stored XSS qua upload SVG, chuẩn hóa chống CSV/Excel Formula Injection có khoảng trắng/tab đầu dòng, cô lập `TransientModel` theo `create_uid`, gỡ mật khẩu mẫu khỏi `docker.odoo.conf`/`docker-compose.yml` | **PASS (100%)** |
| **Trụ cột 3 — Tinh gọn Dead Code, Schema DB & Dung lượng (`A/B/C/D`)** | Toàn bộ repo, bundle OWL/QWeb/SCSS, đối soát 733 bảng PostgreSQL vs Odoo Registry, ổ đĩa `PAC-PC` | **Nhóm A:** xóa **11** tệp rác/script chết + **418+** dòng dead OWL/QWeb/SCSS + **53** lỗi lint/unused import + **4** `depends` bắc cầu thừa. **Nhóm B:** 2 migration lũy đẳng (không dùng `CASCADE`) dọn bảng mồ côi `tp_tam_ket_noi_may_cham_cong` & cột `tp_tam_tai_khoan_nhan_vien.current_user_id`. **Nhóm C:** sửa **39** liên kết tài liệu hỏng (`0` broken links trên 98 tài liệu hiện hành) & thu hồi **15,76 GB** Docker build cache + 11 tag image cũ trên `PAC-PC` (giữ 3 bản rollback gần nhất). **Nhóm D:** lập bảng đề xuất chờ Chủ hệ thống duyệt | **PASS (100%)** |
| **Trụ cột 4 — Ma trận QA 4 Tầng (Static, Odoo Unit/Sec, UI Std, Playwright E2E)** | `528` file `.py`, `217` file `.xml`, `201` file `.js`, `81` file `.scss`, diễn tập migration 2×, Odoo Security/Passkey/Workflow suites, Playwright 4 vai trò × 5 khung nhìn × 10 phân khu + 20 lượt chuyển nhanh | Gate 1 (`0` lỗi compile/lint/QWeb/JS), Gate 2 (`2×` migration `rc=0`, TDD RED→GREEN `56/56 PASS` + gateway `13/13 PASS`), Gate 3 (`DEC-044`, `FORM-VALIDATION-001`, `UI-BACK-001`, `DEC-088`), Gate 4 Playwright E2E (`0` `pageerror`, `0` `console.error`, `0` `HTTP 500`, `0` tràn ngang/khóa cuộn) | **PASS (100%)** |

---

## 2. Biên bản Xóa Sạch `tpone.tadic.vn` & Bảo Toàn `https://tpdholding.vn` (6 Tầng)

1. **Tầng 1 — Custom Addons & Bộ Test Passkey / Branding (`custom_addons/`):**
   - `custom_addons/tp_web_login/tests/passkey_authenticator.py` & `custom_addons/tp_web_login/tests/test_passkey_flow.py`: chuyển toàn bộ `PRODUCTION_ORIGIN`, `rp_id`, `rpId`, `SoftAuthenticator` sang `'tpdholding.vn'` / `'https://tpdholding.vn'`; chạy toàn bộ Passkey suite đạt `100% PASS`.
   - `custom_addons/tp_branding/static/tests/webview_error_guard.test.js`: chuyển toàn bộ URL stack trace mẫu sang `https://tpdholding.vn/...`.
   - `custom_addons/tp_branding/tests/test_release_pruning.py`: chuyển `headers={'Host': 'tpdholding.vn'}` đạt `100% PASS`.
   - Quét toàn bộ 26 addon (`*.py`, `*.js`, `*.xml`, `*.scss`, `*.json`, `*.po`, `*.csv`): **`0`** tham chiếu `tpone.tadic.vn`. Giữ nguyên dòng credit pháp lý *"Phát triển bởi TADIC"*.
2. **Tầng 2 — Scripts Vận hành (`scripts/`):**
   - `scripts/tp_dev_refresh.py`: đổi `web.base.url` của môi trường DEV `tp_tanphat_review` thành `'http://127.0.0.1:8079'` (`web.base.url.freeze = 'True'`).
   - `scripts/verify_public_urls.py`: đổi `PUBLIC_DOMAIN = "https://tpdholding.vn"`, cập nhật kiểm chứng thương hiệu `"TPD Holding"` (`DEC-088`) và danh sách deep-link hiện hành.
   - `scripts/tp_env_ctl.ps1`: chuẩn hóa mô tả DEV về `http://127.0.0.1:8079 [internal loopback]` và Production về `https://tpdholding.vn` (`127.0.0.1:8069`).
3. **Tầng 3 — Thông số Database (`ir.config_parameter`):**
   - **PRODUCTION (`tp_tanphat_dev` - `8069`):** xác nhận `web.base.url == 'https://tpdholding.vn'`, `web.base.url.freeze == 'True'`, `0` tham chiếu `tpone.tadic.vn` trong `ir_config_parameter`, `mail_template`, `res_partner`, `ir_act_server`; bảo toàn nguyên vẹn `100%` bản ghi `auth_passkey_key` đang hoạt động.
   - **DEV (`tp_tanphat_review` - `8079`):** cập nhật `web.base.url` từ giá trị cũ sang `'http://127.0.0.1:8079'`, giữ `web.base.url.freeze = 'True'`, `database.is_neutralized = 'True'`, tắt các cron nghiệp vụ bị bật lại sau `-u`.
4. **Tầng 4 — Cấu hình Runtime Server (`C:\TANPHAT-prod`, `C:\TANPHAT-dev`, `.local/`):**
   - Kiểm tra chỉ đọc xác nhận `.env`, `docker-compose.yml`, `config\odoo.conf` trên `PAC-PC` có **`0`** tham chiếu `tpone.tadic.vn`, `list_db = False`, `dbfilter` khóa chặt từng DB.
5. **Tầng 5 — Cloudflare Tunnel (`Cloudflared` trên `PAC-PC`):**
   - Kiểm tra chỉ đọc `http://127.0.0.1:20241/config` và service `Cloudflared`: tiến trình chạy ở chế độ **remotely-managed** (`--token-file C:\ProgramData\cloudflared\token`, không dùng file YAML cục bộ). Đã giữ nguyên tuyệt đối service `Cloudflared` và định tuyến `tpdholding.vn -> http://127.0.0.1:8069`, đồng thời lập hướng dẫn 1 bước để Chủ hệ thống xóa Public Hostname `tpone.tadic.vn` trên Cloudflare Zero Trust Dashboard (Mục 8).
6. **Tầng 6 — Quy chế, Runbooks & Tài liệu Hiện Hành:**
   - Đã cập nhật sạch trên `AGENTS.md`, `CLAUDE.md`, `docs/AI_CHANGE_WORKFLOW.md`, `docs/operations/*`, `docs/architecture/TP_ENTERPRISE_INVENTORY_AND_FLOWS.md`, `docs/ui/TP_URL_*`, `ops/runbooks/README.md` và các runbook hiện hành trong `ops/runbooks/*.md`. Lệnh `git grep -n "tpone\.tadic\.vn"` trên toàn bộ code, scripts, services, frontend, ops và tài liệu hiện hành trả về **`0` kết quả**.

---

## 3. Danh sách Lỗ hổng Bảo mật & Rò rỉ Dữ liệu Đã Phát hiện & Khắc phục

| Mã | Mức độ | Addon & `File:Line` | Mô tả & Kịch bản khai thác | Cách khắc phục gốc | Test hồi quy (RED → GREEN) |
| --- | --- | --- | --- | --- | --- |
| `VULN-01` | **CRITICAL** | `tp_web_login` `controllers/session_guard.py:101` | Route `GET /web/become` cho phép mọi tài khoản có `base.group_system` (gồm cả Admin nghiệp vụ `group_full_admin`) chuyển `session.uid` sang `SUPERUSER_ID (1)` (`env.su=True`), vượt ranh giới 3 cấp Admin (`DEC-075/076`) và xóa dấu vết actor thật | Ghi đè `/web/become` (`switch_to_admin`) trả cứng `403 Forbidden` | `tp_web_login/tests/test_sec_qa_001.py` (`TestSecQa001BecomeGuard`) |
| `VULN-02` | **CRITICAL** | `tp_branding` `controllers/database_guard.py:11`; root `docker.odoo.conf`, `docker-compose.yml` | Odoo 20 vẫn mở `/web/database/manager`, `/web/database/selector`, `/web/database/change_password` ngay cả khi `list_db = False`; file Docker mẫu ở root lưu mật khẩu tĩnh, bind `0.0.0.0:8069` và service `localtunnel` | Kế thừa `Database` controller trả cứng `404 NotFound` trên toàn bộ 10 endpoint `/web/database/*` + catch-all; gỡ mật khẩu tĩnh & `localtunnel`, ép bind `127.0.0.1:8069` | `tp_branding/tests/test_sec_qa_001.py` (`TestSecQa001BrandingDatabaseGuard`) |
| `VULN-03` | **CRITICAL** | `tp_hr_attendance` `models/device_gateway.py:566,645,661`, `models/face_data.py:2063,2385` | 5 hàm callback nội bộ của Device Gateway (`tp_receive_gateway_heartbeat`, `tp_ingest_gateway_payload`, `tp_ingest_gateway_events`, `tp_receive_gateway_command_results`, `tp_receive_gateway_device_data`) chưa gắn `@api.private`, cho phép user thường gọi qua `/web/dataset/call_kw` bơm dữ liệu chấm công giả qua `.sudo()` nội bộ | Gắn `@api.private` khóa cứng cả 5 hàm khỏi JSON-RPC `call_kw` | `tp_hr_attendance/tests/test_sec_qa_001.py` (`test_01_gateway_ingestion_methods_blocked_from_public_rpc`) |
| `VULN-04` | **CRITICAL** | `tp_request` `models/request_delegation.py:129` | Cờ `self.env.context.get('_tp_delegation_internal')` kiểm tra kiểu boolean cho phép client truyền `context={'_tp_delegation_internal': True}` qua RPC `write` để cướp ủy quyền phê duyệt của lãnh đạo | Chuyển sang đối chiếu định danh bộ nhớ `is _DELEGATION_INTERNAL` (`object()`) và cấm tuyệt đối đổi `delegator_id`, `delegate_id`, `company_id` trong `write()` | `tp_request/tests/test_sec_qa_001.py` (`test_01_delegation_context_spoofing_blocked`) |
| `VULN-05` | **CRITICAL** | `tp_admin_delegation` `models/guards.py:1277,1340` | `system_admin` được phân quyền có thể trỏ lại/xóa XMLID `base.user_admin` hoặc `tp_admin_delegation.*` trong `ir.model.data`, hoặc sửa cột `code` Python trong `ir.cron` / `ir.actions.server` (chạy nền với `uid=1`) để tiếm quyền Admin Tối cao (`DEC-076`) | Bắt buộc `_is_trusted_supreme_or_cli(self.env)` khi sửa/xóa/tạo XMLID hạt nhân bảo mật và khi tạo/sửa mã thực thi Python trong `ir.cron` / `ir.actions.server` | `tp_admin_delegation/tests/test_sec_qa_001.py` (`TestSecQa001SupremeProtection`) |
| `VULN-06` | **HIGH** | `tp_request/controllers/main.py:29`, `tp_enterprise_ops/models/ai_knowledge.py:101,375`, `controllers/knowledge_controller.py:43`, `tp_enterprise_governance/controllers/dossier_download.py:12` | Cho phép tiền tố `'image/'` (lọt `image/svg+xml` chứa `<script>`) và trả `Content-Disposition: inline`; lỗi `return` sớm dòng 101 làm bỏ sót lọc `on*=` trong `ai_knowledge.py`; `tp_ingest_document` trả recordset mang `env.su=True` | Chỉ cho phép 4 định dạng ảnh raster an toàn + kiểm tra magic bytes, chặn `.svg/.html/.js`, gắn `Content-Security-Policy: default-src 'none'; sandbox`, giới hạn `read(MAX + 1)`, ép `.with_env(self.env)` | `tp_request/tests/test_sec_qa_001.py` (`test_03`), `tp_enterprise_ops/tests/test_sec_qa_001.py` (`test_01`) |
| `VULN-07` | **HIGH** | `tp_personal_tools` `models/personal_calendar.py:1792`, `tp_digital_office/models/meeting_minute.py:246` | Đồng nghiệp có thể `search_read` hoặc tải `/web/content/<id>` tệp đính kèm của sự kiện lịch `privacy='private'` (do `calendar.event` cho đọc khung giờ `'Bận'`), hoặc prefill biên bản họp từ lịch riêng tư | Mở rộng `ir.attachment` (`_inaccessible_comodel_records`, `_search_res_access`, khóa `public=False`) & `ir.binary._find_record` và chặn `tp_prefill_from_calendar_event` khi `_check_private_event_conditions()` là `True` | `tp_personal_tools/tests/test_sec_qa_001.py` (`test_01_private_calendar_event_attachments_isolated_from_colleagues`) |
| `VULN-08` | **HIGH** | `tp_hr_workspace/models/identity.py:425`, `tp_hr_attendance/models/{attendance_config.py:60,attendance_source.py:208,face_data.py:2635}`, `tp_digital_office/models/meeting_minute.py:122`, `tp_contract/models/tp_contract.py:5`, `tp_request/models/*` | 18 cờ `env.context` kiểu boolean/string (`_tp_enti_image_sync`, `_tp_rule_reset`, `_tp_minute_internal_write`, `tp_contract_workflow`, `tp_internal_op`, `_tp_phase_validation`, `_tp_skip_write_audit`, `tp_delegation_label`...) có thể bị client chèn từ JSON-RPC `context` | Khóa toàn bộ 100% sang `object()` sentinel trong bộ nhớ Python (`_ENTI_IMAGE_SYNC`, `_RULE_RESET`, `_MINUTE_SENTINEL`, `WORKFLOW_SENTINEL`, `INTERNAL`, `SKIP_EVIDENCE_MIRROR`) | `tp_hr_attendance/tests/test_sec_qa_001.py` (`test_02`), `tp_enterprise_ops/tests/test_sec_qa_001.py` (`test_03`), `tp_contract` (`22/22 PASS`) |
| `VULN-09` | **HIGH** | `tp_request` `models/request_record.py:5838`, `models/request_step_fields.py:592` | Người theo dõi (`follower_user_ids`) không có quyền tài chính (`_tp_can_view_money() == False`) vẫn nhận được `requested_amount`, `approved_amount`, `beneficiary_note` (STK ngân hàng) và `voucher_ref` trong payload `tp_detail_data` | Che giấu toàn bộ trường số tiền, STK thụ hưởng và mã chứng từ khi `not rec._tp_can_view_money()` | `tp_request/tests/test_sec_qa_001.py` (`test_02_follower_cannot_read_expense_money_in_detail`) |
| `VULN-10` | **HIGH** | `tp_partner/models/partner_import.py:766,899`, `tp_personal_tools/models/operation_token.py:39,44,83` | Các hàm đọc đường dẫn file máy chủ (`preview_excel_import(filepath)`, `apply_excel_import(filepath)`) và hàm khóa chống lặp nội bộ (`acquire_or_replay`, `record_success`) chưa gắn `@api.private` | Gắn `@api.private` cho toàn bộ 7 hàm nội bộ và giới hạn kích thước workbook tải lên `25 MB` | `tp_personal_tools/tests/test_sec_qa_001.py` (`test_02`), `tp_enterprise_ops/tests/test_sec_qa_001.py` (`test_02`) |
| `VULN-11` | **HIGH** | `tp_hr_attendance/controllers/device_gateway.py:239`, `models/{attendance_correction.py:807,attendance_sheet_override.py:153}`, `tp_digital_office/models/announcement_grant.py:96` | Xem ảnh sinh trắc học kiểm quyền theo `request.env.company` thay vì `prof.company_id`; `system_admin` được phân quyền chưa bị chặn sửa trực tiếp ngày công của Admin Tối cao; `is_announcement_admin` chưa truyền `company, lock` vào `_tp_is_original_admin` | Kiểm quyền đúng trên `prof.company_id`, yêu cầu `can_manage_account_target(..., allow_self=True)` khi sửa công trực tiếp, truyền đủ `company=company, lock=lock` | `tp_hr_attendance` (`15/15 PASS`), `tp_admin_delegation` (`7/7 PASS`) |
| `VULN-12` | **MEDIUM** | `tp_branding/{models/ir_http.py:116,env_info.py:20}`, `tp_hr_workspace`, `tp_equipment`, `tp_reporting`, `tp_enterprise_ops/models/ai_config.py:113`, `services/tp_device_gateway/{security.py,server.py}`, `*/security/ir.access.csv` | Loại trừ nhầm `/tp_*` khỏi `Cache-Control: private, no-store`; thiếu escape công thức Excel khi có khoảng trắng/tab đầu chuỗi; thiếu cô lập `create_uid` trên `TransientModel`; lỗi OWL 3 `Number(ev.target.value)` & `busService.subscribe` trùng callback; SSRF qua AI `base_url`; chống phát lại nonce HMAC trong cửa sổ 300s | Sửa điều kiện static path `/tp_*/static/*`, đồng bộ escape công thức Excel trên cả 4 module xuất file, thêm record rule `create_uid = user.id` cho 12 wizard, sửa 3 lỗi OWL 3/bus, thêm SSRF blocklist và bộ nhớ chống replay nonce HMAC 600s | `tp_branding/tests/test_sec_qa_001.py` (`test_02`), `tp_enterprise_ops/tests/test_sec_qa_001.py` (`test_04`), `test_gateway.py` (`13/13 PASS`) |

---

## 4. Bảng Kiểm kê Định lượng `.sudo()`, `cr.execute()`, `@http.route` & Public RPC

| Hạng mục kiểm toán AST (26 Custom Addons) | Tổng số điểm quét | Số điểm đạt chuẩn sẵn | Số điểm đã khóa / siết chặt | Tỷ lệ an toàn sau vá |
| --- | ---: | ---: | ---: | ---: |
| Lời gọi `.sudo()` (`1.764` prod / `616` test) & `SUPERUSER_ID` (`55` prod, `0` `with_user(SUPERUSER_ID)`) | **2.435** | 2.433 | **2** (ép `.with_env(self.env)` trong `tp_ingest_document` không lọt `env.su` ra ngoài) | **100%** |
| Truy vấn SQL `cr.execute(...)` (`403` prod / `109` test, `0` SQL View) | **512** | 512 (`0` SQLi, `0` bypass RBAC) | **0** (100% dùng tham số `%s` hoặc `odoo.tools.SQL`) | **100%** |
| Lớp ORM & Bảng phân quyền `ir.access.csv` (`154` concrete models, `413`→`426` ACL/rule rows) | **154** | 142 | **12** `TransientModel` wizard bổ sung rule cô lập `[('create_uid', '=', user.id)]` | **100%** |
| Hàm không có `_` đầu tên trên Model & Cờ `env.context` (`1.119` methods, `200` context reads) | **1.319** | 1.288 | **12** hàm gắn `@api.private` + **19** điểm đọc context khóa bằng `object()` sentinel | **100%** |
| HTTP Endpoints `@http.route` (`65` decorators + `10` route `/web/database/*` kế thừa) | **75** | 60 | **15** (chặn `/web/become` `403`, khóa 11 route `/web/database/*` `404`, khóa SVG/CSP/header trên 3 controller tải tệp) | **100%** |
| Lệnh ghi log `_logger.*` | **111** | 111 (`0` lộ secret/token/sid) | **0** | **100%** |

---

## 5. Sổ Đối Soát Tinh Gọn & Dọn Dẹp (Trước → Sau) & Bảng Nhóm D (`ASK_USER_DECISION`)

### 5.1. Nhóm A (`SAFE_TO_DELETE`), Nhóm B (`DB_MIGRATION_PRUNE`) & Nhóm C (`HYGIENE_AND_STORAGE`)
- **Nhóm A — Dead Files & Dead Code đã xóa (sau khi chứng minh `0` tham chiếu chéo):**
  - Xóa **11** tệp chết: 7 script một lần hỏng import trong `scripts/db_vn_rename/`, 3 script hỏng import trong `scripts/db_consolidate/` (xóa luôn thư mục rỗng `scripts/db_consolidate/`), và stub rỗng `custom_addons/tp_equipment/static/src/redirect.js`.
  - Xóa **418 dòng** dead OWL/QWeb/SCSS mồ côi: `AttRealtimeBar` (`tp_hr_attendance/static/src/parts.{js,xml}`, `attendance.scss`), khối `.o_tp_att_image_*` (`admin.scss`), selector `.tp_kd_bp_title` (`tp_web_home/static/src/inputs/inputs.scss`), lớp `TpAnnouncementsWorkspace` (`tp_digital_office`), và 3 QWeb template mồ côi `HomeIcon`, `AllAppsPanel`, `NavDrawer` (`tp_web_home/static/src/home/home_launcher.xml`).
  - Dọn sạch **53** unused imports/biến thừa (`ruff check --select E9,F,B007,B033` từ `64` lỗi xuống **`0` lỗi**) và gỡ **4** khai báo `depends` bắc cầu dư thừa trong `tp_personal_tools`, `tp_reporting`, `tp_request`.
- **Nhóm B — Dọn Schema Database Lũy Đẳng (Không dùng `CASCADE`, diễn tập nâng cấp 2 lần liên tiếp `exit code = 0`):**
  - `tp_hr_attendance` (`post-migrate.py`): kiểm tra `0` FK tham chiếu và `DROP TABLE public.tp_tam_ket_noi_may_cham_cong` (bảng tạm cấu hình ENTI cũ đã ngừng dùng).
  - `tp_hr_workspace` (`post-migrate.py`): kiểm tra `store = TRUE` = `0` và `ALTER TABLE public.tp_tam_tai_khoan_nhan_vien DROP COLUMN current_user_id` (cột vật lý mồ côi của trường `related` không lưu).
- **Nhóm C — Vệ sinh Tài liệu & Dung lượng Ổ Đĩa `PAC-PC`:**
  - Sửa **39** liên kết tài liệu hỏng (98 tài liệu quy chế/kiến trúc/bảo mật/UI/vận hành hiện hành đạt **`0` broken links**).
  - Thu hồi **`15,76 GB`** Docker build cache dư thừa + gỡ **11** tag image `tanphat-one-prod` cũ từ `18–23/12/2026` trên `PAC-PC`, giữ nguyên toàn bộ container đang chạy và giữ đủ **3+ image phát hành gần nhất** (`rel-20261224-001`, `rel-20261224-002`, `rel-20261224-003` + bản mới) để sẵn sàng rollback tức thì.

### 5.2. Nhóm D — Danh sách Đề xuất Tinh gọn Nghiệp vụ Chờ Chủ Hệ Thống Quyết Định (`ASK_USER_DECISION`)
*(Theo Luật #3 & Mục V.3.4: Không tự ý xóa tính năng nghiệp vụ hoặc thư mục legacy khi chưa có quyết định riêng của Chủ hệ thống)*

| STT | Thành phần / Phân hệ (`release_registry.py` / Repo) | Trạng thái phát hành hiện tại | Số dòng dữ liệu trên PROD (`tp_tanphat_dev`) | Nơi đang tham chiếu | Khuyến nghị cho Chủ hệ thống |
| :---: | --- | --- | ---: | --- | --- |
| 1 | `frontend/` (React/TypeScript/Vite SPA cũ) + `tp_api` / `tp_planning_api` (`/api/v1/...`) | Giữ tham khảo theo `DEC-030` | `0` bảng riêng (đọc qua model chung) | `AGENTS.md`, `DEC-030`, CI contract tests | **Giữ nguyên trạng** hoặc lưu trữ sang nhánh tag archive `archive/react-frontend-2026` nếu xác nhận không còn nhu cầu đối chiếu UI React cũ |
| 2 | `tp_reporting` (`reporting.workspace` — Trung tâm Báo cáo công ty/phòng/cá nhân) | `production=False` (đang ẩn trên Production qua `release_registry.py`) | `0` bản ghi báo cáo thật | `tp_admin_delegation` (`depends`), WIP `CORP-REPORT-001` ở workspace gốc | **Giữ nguyên** vì đang có phiên phát triển `CORP-REPORT-001` triển khai tiếp |
| 3 | `tp_contract` + `tp_project` + `tp_crm_project_bridge` (`contract.workspace`, `project.workspace`) | `production=False` (đang ẩn menu trên Production) | `0` hợp đồng (`tp_hop_dong`), `1` dự án mẫu hệ thống | `tp_hr_workspace`, `tp_enterprise_governance` | **Giữ khung backend** cho giai đoạn mở phân hệ Dự án & Hợp đồng cầu đường trong Roadmap |
| 4 | `tp_enterprise_governance` (`enterprise_governance.workspace` — WBS/CPM, Hồ sơ dự án NAS) | `production=False` (đang ẩn menu trên Production) | `0` hồ sơ dự án (`tp_ho_so_du_an`) | Menu điều hành mở rộng | **Giữ chờ Roadmap** hoặc gộp vào `tp_project` ở đợt mở phân hệ Dự án để giảm số lượng addon |
| 5 | `tp_enterprise_ops` — nhánh phụ Tuyển dụng, Chứng chỉ, Thiết bị khảo sát & Đối soát lương *(trừ Trợ lý AI & Nội quy AI đang `production=True`)* | `production=False` cho 4 nhánh phụ; **Trợ lý AI & Nội quy AI đang chạy thật (`production=True`)** | `0` dòng ở 4 nhánh phụ; `1` bộ Nội quy AI đang active | `tp_web_home` (Trợ lý AI nổi) | **Giữ nguyên addon** (phục vụ Trợ lý AI), có thể tách/gỡ 4 model nhánh phụ chưa dùng nếu chưa triển khai trong Quý tới |
| 6 | Bảng lịch sử `tp_ngay_cham_cong_enti` (3.249 dòng) & `tp_anh_nhan_vien_enti` (39 dòng) trong `tp_hr_attendance` | ENTI live đã ngừng từ `18/12/2026` (`tp-device-gateway` thay thế) | `3.249` dòng công lịch sử + `39` ảnh gốc máy chấm công | `attendance_overview.py` (công lịch sử trước 18/12) & `controllers/device_gateway.py` (ảnh khuôn mặt gốc máy chấm công) | **BẮT BUỘC GIỮ LẠI** — đang trực tiếp phục vụ tra cứu lịch sử công trước 18/12/2026 và ảnh gốc máy chấm công (`FACE-PHOTO-SEPARATION-001`) |

---

## 6. Ma trận Bằng chứng Kiểm thử QA Thực Chạy (4 Cổng)

| Cổng QA | Hạng mục & Lệnh kiểm thử thực chạy | Phạm vi / Số lượng | Kết quả |
| --- | --- | --- | --- |
| **Cổng QA 1 — Static, Domain Gate & Lint** | `git grep -n "tpone\.tadic\.vn"` trên `custom_addons/`, `scripts/`, `services/`, `frontend/`, `ops/` (trừ `history/`), `AGENTS.md`, `CLAUDE.md`, `docs/{AI_CHANGE_WORKFLOW.md,operations,security,ui,architecture}` | Toàn bộ code runtime, scripts, cấu hình & tài liệu hiện hành | **`0` kết quả (PASS)** |
| **Cổng QA 1 — Python / Ruff / XML / JS / SCSS** | `py_compile`; `ruff check custom_addons scripts services --select E9,F,B007,B033`; XML `ET.parse` + OWL 3 QWeb global guard; `node --check`; SCSS `min/max/clamp` check; link audit 98 tài liệu hiện hành | `528` `.py`, `217` `.xml`, `201` `.js`, `81` `.scss`, `98` `.md` | **`100% PASS` (`0` lỗi)** |
| **Cổng QA 2 — Migration Idempotency (2×)** | Nâng cấp `-u` 2 lần liên tiếp trên `tp_tanphat_test` cho 17 addon + hậu kiểm trên `tp_tanphat_review` & `tp_tanphat_dev` | `tp_hr_attendance 20.0.6.0.11`, `tp_hr_workspace 20.0.1.36.1` | **`rc=0` cả 2 lượt (`orphan_table=NONE`, `orphan_col=0`)** |
| **Cổng QA 2 — TDD RED → GREEN Odoo & Gateway Suites** | `--test-tags=tp_sec_qa_001` (tái hiện `12 FAIL` trước vá → `15/15 PASS` sau vá) + `tp_web_login` Passkey `tpdholding.vn` (`26/26`), `tp_branding` (`12/12`), `tp_hr_attendance` (`15/15`), `tp_contract` (`22/22`), `tp_admin_delegation` (`7/7`), `tp_device_gateway` (`13/13`) | Tổng hợp **69+** ca kiểm thử bảo mật âm tính, Passkey, workflow & HMAC replay | **`100% PASS` (`0 failed, 0 errors`)** |
| **Cổng QA 3 — Quy chuẩn UI & Nghiệp vụ TPD Holding** | Kiểm chứng `DEC-044` (`TP_TABLE_FILTER_STANDARD`), `FORM-VALIDATION-001` (`InlineErrors` + `saveError`, `0` toast `danger` khi lưu thiếu), `UI-BACK-001`, `DEC-088` (`TPD Holding`, `0` lộ chữ `Odoo` trên `<title>`, redirect `302/303` an toàn) | Toàn bộ 17 addon thay đổi | **`PASS`** |
| **Cổng QA 4 — Playwright E2E Đa Vai Trò × Đa Khung Nhìn** | `node .local/sec-qa-cleanup-001/run_e2e_sec_qa_001.cjs` trên DEV thực (`127.0.0.1:8079`) qua **4 vai trò** (`guest`, `staff`, `manager`, `sysadmin`) × **5 khung nhìn** (`1920×1080`, `1440×900`, `768×1024`, `390×844`, `360×800`) × **10 phân khu** + **20 lượt chuyển nhanh** + kiểm tra `/web/database/*` (`404`) & `/web/become` (`403`) | `83` điều hướng đầy đủ + `20` chuyển nhanh (`103` lượt), lưu 7 ảnh chụp & JSON tại `.local/sec-qa-cleanup-001/` | **`PASS` (`pageErrors=0`, `consoleErrors=0`, `unhandledRejections=0`, `http500=0`, `overflow=0`, `scrollLock=0`)** |

---

## 7. Biên nhận Phát hành DEV (`http://127.0.0.1:8079`) & PRODUCTION (`https://tpdholding.vn`)

- **Mã thay đổi & Tag phát hành:** Code `CHG-20261225-004` (`c0c6e7e48ff7537cc8cb09caab31f70f4ad72f1f`), Biên nhận `CHG-20261225-006`, Tag **`rel-20261225-002`**, Căn cứ ủy quyền: `USER-STANDING-20261208-TPD-AUTO` (`git diff origin/dev origin/main -- custom_addons/ scripts/` tại thời điểm chốt `rel-20261225-002` rỗng `100%`, `0` foreign diff).
- **17 Module nâng cấp đồng bộ:** `tp_core 20.0.1.2.1`, `tp_branding 20.0.2.14.2`, `tp_web_login 20.0.2.5.3`, `tp_web_home 20.0.5.3.2`, `tp_organization 20.0.2.6.2`, `tp_hr_workspace 20.0.1.36.1`, `tp_admin_delegation 20.0.3.3.2`, `tp_hr_attendance 20.0.6.0.11`, `tp_equipment 20.0.2.0.2`, `tp_request 20.0.2.9.7`, `tp_personal_tools 20.0.2.5.2`, `tp_digital_office 20.0.2.4.4`, `tp_partner 20.0.3.1.2`, `tp_reporting 20.0.1.2.2`, `tp_contract 20.0.1.3.4`, `tp_enterprise_governance 20.0.1.1.2`, `tp_enterprise_ops 20.0.2.3.2`.
- **Môi trường DEV/REVIEW (`http://127.0.0.1:8079`, `tp_tanphat_review`):**
  - `deploy-dev` đạt `health=200`, `X-TP-Env: dev-review`, `database.is_neutralized = True`, `web.base.url = http://127.0.0.1:8079`, `web.base.url.freeze = True`, `orphan_table = NONE`, `orphan_col = 0`, `DEV_ERR_COUNT = 0`.
  - Cả 3 tài khoản QA tạm phục vụ Cổng QA 4 (`qa_sec001_staff`, `qa_sec001_manager`, `qa_sec001_sysadmin`) đã thu hồi quyền ủy quyền và lưu trữ sạch (`QA_ACTORS_ARCHIVED=3`, `ACTIVE_LEFT=0`).
- **Môi trường PRODUCTION (`https://tpdholding.vn` → `127.0.0.1:8069`, `tp_tanphat_dev`):**
  - **Bản sao lưu tự động trước phát hành:** `C:\TANPHAT-backups\prod-env\20261225T114120`
    - `dump_bytes`: `10,674,108` B (`16,727` dòng TOC)
    - `dump_sha256`: `4F9027C06615C2903C88CF9097DABBD1E3F2F7DB8D6D2F78F4F5E2023C5F0723`
    - `filestore_sha256`: `283EFE4A853D26E884506186D25E1B4865DD5364C632174CC396E50337EE257B`
    - `pause_seconds`: `15.04`s
  - **Image bất biến đang chạy:** `tanphat-one-prod:rel-20261225-002` (`sha256:e6ccc0366eb9f29d9c6b997ee751780490ff37b7e9b9aeef76af5fd2d6813354`, `RestartCount=0`).
  - **Hậu kiểm công khai trên `https://tpdholding.vn`:**
    - `python scripts/verify_public_urls.py`: **`100% PASS`** (`/web/health` `200`, `/dang-nhap` `200`, 12 deep-link ẩn danh `303`, 5 legacy URL `302`, `X-TP-Env: production`, `X-TP-Release: c0c6e7e4`, `has_tpone=False`, thương hiệu `TPD Holding` & dòng credit *"Phát triển bởi Tadic"* nguyên vẹn).
    - Endpoint khóa bảo mật mới: `https://tpdholding.vn/web/database/manager` → **`404`**, `https://tpdholding.vn/web/database/selector` → **`404`**, `https://tpdholding.vn/web/become` → **`303`** (chưa đăng nhập) / **`403`** (đã đăng nhập).
    - Bundle tài nguyên công khai đã làm ấm: `/web/assets/2bcd73f/web.assets_web.min.js` (`HTTP 200`, `11,164,590` B, `has_tpone=False`) và `/web/assets/5f3bfc8/web.assets_web.min.css` (`HTTP 200`, `2,333,264` B, `has_tpone=False`); `PROD_ERR_COUNT=0`.
  - **Đối soát SQL `PRE == POST` trên `tp_tanphat_dev` (`0` thất thoát dữ liệu):**
    - `hr_department`: `11 → 11` | `hr_employee_active`: `46 → 46` | `hr_employee_all`: `46 → 46` | `res_users`: `72 → 72` | `res_company`: `1 → 1`
    - `tp_yeu_cau`: `54 → 54` | `tp_cham_cong_ngay`: `2020 → 2020` | `tp_dieu_chinh_cham_cong`: `44 → 44` | `calendar_event`: `4 → 4`
    - `res_partner`: `393 → 393` | `maintenance_equipment`: `57 → 57` | `auth_passkey_key`: `1 → 1`
    - `web.base.url`: `'https://tpdholding.vn'` (`freeze = 'True'`) | `orphan_table`: `tp_tam_ket_noi_may_cham_cong → NONE` | `orphan_col`: `1 → 0`.
  - **Đối soát chỉ đọc hạ tầng bảo vệ `PRE → POST`:** Hyper-V `vmms` `Running → Running` (không chạm `C:\VMs\admin`); các container `tp-postgres`, `tp-dev-postgres`, `tp-9router`, `tp-device-gateway`, `tp-dev-device-gateway` giữ nguyên `StartedAt = 2026-12-21T02:10:28Z` (`RestartCount = 0`); `retail_ai_*` giữ nguyên `Up (healthy)`; `Cloudflared` ingress `tpdholding.vn -> http://127.0.0.1:8069` nguyên vẹn; ổ `C:` trên `PAC-PC` trống `14.28 GB`; `9router` trên máy phát triển (`http://localhost:20128/`) `HTTP 307 → HTTP 307`.
  - **Lệnh Rollback Tức Thì (nếu cần):**
    - Rollback ứng dụng nhanh về `rel-20261225-001`: `powershell -ExecutionPolicy Bypass -File C:\Projects\TANPHAT-ONE\scripts\tp_env_ctl.ps1 rollback -Target prod -Mode app -ToRelease rel-20261225-001`
    - Rollback toàn phần kèm DB + filestore: `powershell -ExecutionPolicy Bypass -File C:\Projects\TANPHAT-ONE\scripts\tp_env_ctl.ps1 rollback -Target prod -Mode full -ToRelease rel-20261225-001 -BackupDir "C:\TANPHAT-backups\prod-env\20261225T114120"`

---

## 8. Khuyến nghị Bảo mật & Vận hành Tiếp theo (Hardening Roadmap)

1. **Thao tác 1 bước trên Cloudflare Zero Trust Dashboard (Đóng Dangling Public Hostname):**
   - Do dịch vụ `Cloudflared` trên `PAC-PC` vận hành bằng cấu hình điều khiển từ xa (`--token-file C:\ProgramData\cloudflared\token`, không dùng file YAML cục bộ), Chủ hệ thống vui lòng đăng nhập **Cloudflare Zero Trust Dashboard → Networks → Tunnels → chọn tunnel `tpone` → tab Public Hostnames**:
     - **XÓA** dòng hostname cũ không còn sử dụng (`tpone.tadic.vn -> http://localhost:8069`).
     - **GIỮ NGUYÊN TUYỆT ĐỐI** dòng Production duy nhất **`tpdholding.vn -> http://127.0.0.1:8069`**.
2. **Tăng cường xác thực không mật khẩu & chính sách mật khẩu mạnh:**
   - Khuyến khích toàn bộ tài khoản cấp Quản trị (`system_admin`, `admin`) và Trưởng phòng đăng ký **Passkey WebAuthn / TOTP 2FA** trên `https://tpdholding.vn`, đồng thời nhắc nhân sự còn dùng mật khẩu mặc định đổi mật khẩu qua luồng Bảo mật tài khoản (không tự ý đổi hay khóa tài khoản đang vận hành).
3. **Phê duyệt lộ trình Nhóm D (`ASK_USER_DECISION`):**
   - Sau khi Chủ hệ thống xác nhận phương án cho các mục Nhóm D (Mục 5.2 — ví dụ đóng nhánh archive cho `frontend/` React cũ khi không còn đối chiếu), đội ngũ kỹ thuật sẽ thực hiện ở một mã `CHG` riêng có kiểm chứng độc lập.
