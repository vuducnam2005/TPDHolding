# TPD Holding — Báo cáo Phân tích, Gỡ bỏ & Nghiệm thu `KD-PRUNE-001` (`DEC-094`)

- **Mã hạng mục:** `KD-PRUNE-001` (`CHG-20261221-001`, `DEC-094`)
- **Ngày thực hiện:** `21/12/2026`
- **Căn cứ phát hành:** `USER-STANDING-20261208-TPD-AUTO` (theo `DEC-077` và chỉ thị phát hành `08/12/2026`)
- **Mục tiêu:** Phân tích toàn diện và gỡ bỏ hoàn toàn (clear sạch 100%) phân hệ phần mềm **Phòng Kế hoạch - Kinh doanh (`KH-KD` / `custom_addons/tp_kd_workspace`)** cùng 41 bảng CSDL, 20 cột mở rộng `kd_*`, menu/route/thẻ ứng dụng/công cụ AI và toàn bộ metadata mồ côi; đồng thời **tách phụ thuộc (decouple) và bảo toàn 100% (`0` ảnh hưởng)** mọi tính năng, dữ liệu thật và phân quyền đang hoạt động.

---

## 1. Pha 1 — Kết quả Phân tích Chỉ đọc (`default_transaction_read_only=on`) & Ranh giới An toàn

### 1.1. Nhóm Gỡ bỏ Hoàn toàn (`custom_addons/tp_kd_workspace`)
1. **Mã nguồn Addon:** Xóa toàn bộ `custom_addons/tp_kd_workspace` (`98` tệp: models, controllers, OWL/JS/XML/SCSS, security `tp_kd_workspace.group_scoped_staff`, record rules, menus, actions, views, unit tests).
2. **Kiểm kê `COUNT(*)` 41 bảng CSDL thuộc `tp_kd_workspace` trên DEV (`tp_tanphat_review`) & Production (`tp_tanphat_dev`) trước khi xóa:**
   - **40/41 bảng nghiệp vụ bền vững & bảng liên kết:** đều có chính xác **`0` dòng** trên cả DEV và Production (`tp_ben_tham_gia_du_an`, `tp_de_nghi_thanh_toan`, `tp_gia_tri_de_nghi_thanh_toan`, `tp_gia_tri_giao_khoan`, `tp_gia_tri_goi_thau`, `tp_gia_tri_ke_hoach_dinh_ky`, `tp_gia_tri_lich_su_de_nghi_thanh_toan`, `tp_gia_tri_lich_su_giao_khoan`, `tp_gia_tri_lich_su_ke_hoach_dinh_ky`, `tp_gia_tri_lich_su_nghiem_thu`, `tp_gia_tri_lich_su_san_luong`, `tp_gia_tri_nghiem_thu`, `tp_gia_tri_san_luong`, `tp_giao_khoan`, `tp_goi_thau`, `tp_ho_so_kinh_doanh`, `tp_ho_so_nang_luc`, `tp_ke_hoach_dinh_ky`, `tp_lich_su_cong_viec`, `tp_lich_su_de_nghi_thanh_toan`, `tp_lich_su_dieu_hanh_phong_kinh_doanh`, `tp_lich_su_giao_khoan`, `tp_lich_su_ho_so_nang_luc`, `tp_lich_su_ke_hoach_dinh_ky`, `tp_lich_su_nghia_vu_ho_so`, `tp_lich_su_nghiem_thu`, `tp_lich_su_san_luong`, `tp_lk_co_hoi_ho_so_nang_luc`, `tp_nghia_vu_ho_so`, `tp_nghiem_thu`, `tp_nhat_ky_du_an`, `tp_quyen_kinh_doanh`, `tp_san_luong`, `tp_tam_bao_cao_kinh_doanh`, `tp_tam_cap_nhat_cong_viec`, `tp_tam_cap_nhat_du_an`, `tp_tam_chuyen_trang_thai_kinh_doanh`, `tp_tam_dieu_hanh_phong_kinh_doanh`, `tp_tam_gia_tri_co_hoi_kinh_doanh`, `tp_tam_tong_quan_du_an`).
   - **1/41 bảng `TransientModel` (`tp_tam_tong_quan_kinh_doanh` / `tp.kd.overview`):** chỉ chứa `2` dòng bộ đệm wizard tạm thời trên DEV & Production (`0` dữ liệu nghiệp vụ bền vững, `0` tệp đính kèm `ir.attachment` gắn với model `tp_kd_workspace`, `0` bản ghi `tp.data.trash`).
   - *(Ngoài ra, migration xử lý luôn 3 bảng lịch sử từng xuất hiện trên bản local cũ `tp_bo_du_lieu_mau_kinh_doanh`, `tp_ban_ghi_du_lieu_mau_kinh_doanh`, `tp_lk_cong_viec_nguoi_thuc_hien_kd` nếu tồn tại).*
3. **20 cột vật lý `kd_*` mở rộng riêng của `tp_kd_workspace` trên 5 bảng chuẩn (đã xác minh `0` addon còn lại đọc/ghi):**
   - `crm_lead` (9 cột, toàn bộ `0` non-null trên Production): `kd_package_id`, `kd_source`, `kd_route`, `kd_deadline`, `kd_scope`, `kd_bid_state`, `kd_checklist`, `kd_receipt`, `kd_head_version`.
   - `crm_team` (1 cột): `kd_department_id`.
   - `project_project` (5 cột): `kd_investor_id`, `kd_deadline`, `kd_scope`, `kd_lifecycle`, `kd_version`.
   - `project_task` (4 cột): `kd_contract_id`, `kd_responsible_id`, `kd_deliverable`, `kd_command_version`.
   - `ir_attachment` (1 cột): `kd_head_archived` (chỉ là cờ boolean mặc định `false`, không chứa blob hay liên kết tệp).
4. **Điểm vào UI / URL / Release Registry / Trợ lý AI đã gỡ sạch:**
   - Gỡ toàn bộ menu `Kế hoạch Kinh doanh`, thẻ KH-KD trên Trang chủ, Home Layout Catalog (`home_layout_catalog.py`, tự động lọc bỏ an toàn nếu JSON cũ từng lưu `menu:tp_kd_workspace.*`), App Switcher 9 chấm và Tìm kiếm toàn cục.
   - Gỡ feature `'kd.workspace'` khỏi `tp_branding/release_registry.py` và toàn bộ `19` route `/app/khkd/*`, `/app/ke-hoach-kinh-doanh*` khỏi `brand_routes.py` & `brand_routes.js` → truy cập URL cũ trả trang **404 sạch của TPD Holding** (`TpNotFoundAction`) kèm nút quay về `/app/trang-chu`, `0` traceback server.
   - Gỡ toàn bộ tool/prompt/citation KH-KD (`tp.bid.package`, `tp.periodic.plan`, `tp_kd_workspace.*`, `kd.workspace`) trong `tp_enterprise_ops/models/{ai_tools.py,ai_assistant.py}`.

### 1.2. Đánh giá `tp_contract` (21 bảng) & `tp_planning_api`
- Toàn bộ 21 bảng của `tp_contract` hiện có **`0` dòng** trên cả DEV và Production.
- Tuy nhiên, ứng dụng **CRM đang chạy thật (`tp_partner`)** có phụ thuộc trực tiếp vào `tp_contract` (tab `Hợp đồng`, các trường `tp_contract_ids`, `tp_contract_count`, `tp_contract_value` trên `res.partner` và bảng Top Đối tác trên Tổng quan CRM), đồng thời `tp_planning_api` cung cấp contract `/api/v1/contracts` theo quy tắc giữ nguyên REST contract tại `AGENTS.md` Mục 2.
- **Phương án an toàn nhất đã áp dụng:** Giữ `tp_contract` (`20.0.1.3.3`) và `tp_planning_api` đã cài đặt để CRM và `/api/v1/contracts` hoạt động nguyên vẹn `0` lỗi; tách hoàn toàn `tp_contract` khỏi `tp_kd_workspace` (`form_view_ref`, `tp_kd_leaf`), chuyển canonical path sang `/app/hop-dong*` và khóa dưới cổng riêng `'contracts.workspace'` (`production=False`).

### 1.3. Nhóm Thành phần Dùng chung Mang Tiền tố `kd` Đã Tách & Bảo toàn 100%
1. **Widget `tp_kd_relation` / `tp_hr_relation` (`TpRelationField`):** chuyển sang `custom_addons/tp_web_home/static/src/search/relation_tools.{js,xml,scss}` (đăng ký cả tên mới `"tp_hr_relation"` lẫn bí danh tương thích `"tp_kd_relation"`), cập nhật `tp_hr_workspace/views/{employment_contract.xml,identity_org.xml}` dùng `widget="tp_hr_relation"`.
2. **Bộ lọc bảng chuẩn `DEC-044`:** giữ nguyên 100% `.tp_kd_filter_bar`, `.tp_kd_quick_states`, `.tp_kd_clear`, `.tp_kd_quick_filter`, `.tp_kd_advanced` và khóa `tp_kd_relation` trong `tp_web_home` & `tp_hr_workspace`.
3. **Sổ bổ nhiệm Trưởng phòng dùng chung `tp.kd.department.role` & `tp.kd.department.role.event`:** giữ nguyên 100% model gốc tại `tp_project/models/department_role.py` và dữ liệu bảng `tp_trach_nhiem_phong_kinh_doanh` (`3` dòng trên Prod) & `tp_lich_su_trach_nhiem_phong_kinh_doanh` (`11` dòng trên Prod); chỉ gỡ lớp mở rộng riêng của KH-KD.
4. **Ứng dụng CRM (`tp_partner 20.0.3.1.0` + `crm` + `tp_crm_project_bridge 20.0.1.4.2`):** bảo toàn 100% **223 hồ sơ đối tác CRM + 40 liên hệ** và trình nhập Excel 13 sheet (`parse_khkd_workbook`); tách sạch `tp_partner` khỏi `tp_kd_workspace.group_scoped_staff`, `tp.project.participation` và `tp.allocation` (tính `tp_project_ids`/`tp_project_count` trực tiếp từ `project.project.partner_id`).
5. **Phân hệ `Lập KH và Báo cáo` (`tp_reporting` — `CORP-REPORT-001`):** giữ nguyên 100%, không chạm bất kỳ tệp nào của `tp_reporting`.

### 1.4. Cổng An toàn Dữ liệu Tổ chức & Nhân sự Thật (`hr.department` ID `18` — `"Phòng Kinh doanh"`)
Kết quả truy vấn chỉ đọc trên **Production (`tp_tanphat_dev`)** xác nhận tồn tại phòng ban `hr_department(id=18, name='Phòng Kinh doanh', active=true, manager_id=57)` đang gắn với **6 nhân sự thật** và lịch sử chấm công / khuôn mặt SenseFace 7B / đơn từ / thiết bị thật:

| Emp ID | Mã NV | Họ và tên | User ID | Login | TK Active | Ngày công (`tp_cham_cong_ngay`) | Khuôn mặt (`tp_du_lieu_khuon_mat`) | Yêu cầu (`tp_yeu_cau`) | Thiết bị (`maintenance_equipment`) | Lịch (`calendar_event`) | Việc cá nhân (`project_task`) |
|---:|:---|:---|---:|:---|:---:|---:|---:|---:|---:|---:|---:|
| 57 | `TP012` | Chu Thị Thuỳ Anh *(Trưởng phòng)* | 34 | `anhctt` | Có | 50 | 1 | 6 | 1 | 1 | 0 |
| 58 | `TP013` | Lê Thị Thanh | 36 | `thanhlt` | Có | 50 | 1 | 0 | 1 | 0 | 0 |
| 59 | `TP014` | Nguyễn Việt Tuấn Anh | 35 | `anhnvt` | Có | 49 | 1 | 0 | 1 | 0 | 0 |
| 60 | `TP021` | Đào Lan Anh | 38 | `anhdl` | Có | 50 | 1 | 0 | 1 | 0 | 0 |
| 61 | `TP062` | Nguyễn Thái Doanh | 39 | `doanhnt` | Có | 50 | 1 | 2 | 0 | 0 | 1 |
| 62 | `TP063` | Trần Châu Anh | 40 | `anhtc` | Khóa | 48 | 1 | 0 | 1 | 0 | 1 |

> [!IMPORTANT]
> Theo đúng **Quy tắc Cổng An toàn Dữ liệu Thật**:
> - **Bảo toàn nguyên vẹn 100%** bản ghi `hr_department(id=18, name='Phòng Kinh doanh')`, 6 hồ sơ nhân sự, tài khoản đăng nhập, 297 bản ghi ngày công, 6 hồ sơ khuôn mặt trên máy chấm công SenseFace 7B, 8 đơn yêu cầu, 5 thiết bị cấp phát và sổ bổ nhiệm Trưởng phòng.
> - Trước khi xóa nhóm `tp_kd_workspace.group_scoped_staff`, migration `tp_core 20.0.1.2.0` tự động ghi trực tiếp các nhóm quyền nền còn hiệu lực mà nhóm đó từng kế thừa (`base.group_user`, `base.group_allow_export`, `tp_core.group_user`, `project.group_project_user`, `sales_team.group_sale_salesman`, `hr_timesheet.group_hr_timesheet_user`...) vào `res_groups_users_rel` cho các tài khoản liên quan để không ai bị rớt quyền Việc cá nhân, Chấm công, Yêu cầu hay CRM.
> - Danh sách 6 nhân sự trên được báo cáo nguyên trạng để Lãnh đạo / Quản trị HR chủ động quyết định điều chuyển hoặc lưu trữ phòng ban trên **Sơ đồ tổ chức** khi cần.

---

## 2. Pha 2 — Kiến trúc Tách Phụ thuộc & Migration Dọn Sạch (`tp_core 20.0.1.2.0`)

1. **12 Addon nâng phiên bản & gỡ sạch hook `tp_kd_workspace`:**
   - `tp_core` (`20.0.1.1.0` → `20.0.1.2.0`): bổ sung `migrations/20.0.1.2.0/pre-migrate.py`.
   - `tp_web_home` (`20.0.5.0.0` → `20.0.5.1.0`): tiếp nhận widget `TpRelationField` (`tp_hr_relation` / `tp_kd_relation`), dọn thẻ/catalog/launcher KH-KD.
   - `tp_branding` (`20.0.2.13.0` → `20.0.2.14.0`): gỡ `'kd.workspace'` và 19 route `/app/khkd/*`, thêm `'contracts.workspace'` (`production=False`) + canonical `/app/hop-dong*`.
   - `tp_project` (`20.0.1.1.3` → `20.0.1.1.4`), `tp_contract` (`20.0.1.3.2` → `20.0.1.3.3`), `tp_crm_project_bridge` (`20.0.1.4.1` → `20.0.1.4.2`).
   - `tp_partner` (`20.0.3.0.1` → `20.0.3.1.0`), `tp_hr_workspace` (`20.0.1.32.6` → `20.0.1.33.0`), `tp_personal_tools` (`20.0.2.4.4` → `20.0.2.5.0`), `tp_admin_delegation` (`20.0.3.1.1` → `20.0.3.2.0`, xóa `data/full_admin_access.xml`), `tp_enterprise_ops` (`20.0.2.2.3` → `20.0.2.3.0`), `tp_enterprise_governance` (`20.0.1.0.6` → `20.0.1.1.0`).
2. **Cơ chế `pre-migrate.py` một lệnh không `KeyError`, không `DROP ... CASCADE`:**
   - Chạy ở `tp_core` (nút gốc của đồ thị phụ thuộc custom addons) ngay đầu lệnh `odoo-bin -u ...` trước khi các addon con nạp registry.
   - Chốt cổng an toàn kiểm tra `COUNT(*) = 0` trên toàn bộ bảng bền vững KH-KD, `0` attachment bền vững và `0` FK ngoài phạm vi trước khi xóa.
   - Thực thi `ALTER TABLE ... DROP COLUMN` tường minh cho 20 cột `kd_*` và `DROP TABLE` tường minh theo đúng thứ tự tô-pô FK cho toàn bộ 41 bảng KH-KD (**`0` câu lệnh `CASCADE`**).
   - Dọn sạch 100% metadata thuộc `tp_kd_workspace` trong `ir_act_window_view`, `ir_act_window`, `ir_act_server`, `ir_act_client`, `ir_actions`, `ir_ui_menu`, `ir_ui_view`, `ir_filters`, `ir_access`, `res_groups`, `ir_model_constraint`, `ir_model_relation`, `ir_model_inherit`, `ir_model_fields_selection`, `ir_model_fields`, `ir_model`, `ir_model_data`, `ir_module_module_dependency` và `ir_module_module`.

---

## 3. Pha 3 — Bằng chứng Kiểm thử Hồi quy Toàn Hệ thống

1. **Kiểm tra tĩnh:**
   - `py_compile`: **`487/487` tệp Python PASS**.
   - `ET.parse`: **`214/214` tệp XML PASS**.
   - `node --check`: **`6/6` tệp JS sửa đổi PASS**.
   - `ruff check --select E9,F,B` trên toàn bộ tệp Python chạm tới: **`0` lỗi `E9`/`F`**.
   - `git diff --check`: **`0` lỗi whitespace/conflict**.
   - Quét tham chiếu toàn bộ `custom_addons/`: **`0` tham chiếu gãy** tới `tp_kd_workspace`, `tp.kd.overview`, `tp.kd.grant`, `tp.bid.package`, `/app/khkd`.
2. **Diễn tập Migration 2 lần (Idempotency) trên `tp_tanphat_test`:**
   - **Lần 1 (`odoo-bin -u ...`):** `rc=0`, `0` ERROR/CRITICAL/Traceback; bảo toàn `94` liên kết nhóm quyền cho `11` user; xóa sạch `41` bảng KH-KD (`775 → 734` bảng `public`, `244 → 203` bảng `tp_`), `20` cột `kd_*`, `43` `ir_model`, `1,029` `ir_model_fields`, `0` dòng `ir_model_data`/`ir_module_module` của `tp_kd_workspace`.
   - **Lần 2 (`odoo-bin -u ...` lặp lại):** `rc=0`, `0` ERROR/CRITICAL/Traceback, chứng minh **idempotent 100%**.
3. **Automated Tests Odoo trên `tp_tanphat_test` (chứng minh `0` ảnh hưởng tới mọi phân hệ khác):**
   - `tp_web_home`: **`36/36 PASS`** | `tp_web_login`: **`22/22 PASS`** | `tp_branding`: **`54/54 PASS`** (`test_release_registry_unit.py` `5/5 PASS`).
   - `tp_contract`: **`81/81 PASS`** | `tp_partner`: **`45/45 PASS`** | `tp_crm_project_bridge`: **100% PASS**.
   - `tp_hr_workspace` (các bộ tách phụ thuộc `TestPersonalAccountRole`, `TestHrEmploymentContract`, `TestIdentityOrg`, `TestDirectoryReadonly`, `TestHrSelfProfile`, `TestHrWorkspace`, `TestEmployeeDeleteEntry`): **`77/77 PASS`** | `tp_hr_bank`: **100% PASS** | `tp_hr_attendance` (face data, device gateway, logic, rollover, prune, brand): **100% PASS**.
   - `tp_request` (backend định tuyến & phê duyệt): **`112/112 PASS`** | `tp_personal_tools`: **`40/40 PASS`** | `tp_equipment`: **`23/23 PASS`**.
   - `tp_digital_office`: **`33/33 PASS`** | `tp_enterprise_ops`: **`42/42 PASS`** | `tp_enterprise_governance`: **`9/9 PASS`**.
   - `tp_admin_delegation` (backend 3 tầng Admin `DEC-062`/`DEC-076`): **`78/78 PASS`** | `tp_data_admin`: **`19/19 PASS`** | `tp_reporting`: **`48/48 PASS`**.

---

## 4. Pha 4 — Biên nhận Triển khai DEV/REVIEW & Phát hành Production (`rel-20261221-001 / db74b319`)

### 4.1. Môi trường DEV/REVIEW (`127.0.0.1:8079` / `tp_tanphat_review`)
- **Commit SHA (`origin/dev`):** `db74b319d410cc9bc938e9697736a29e40a6f7cd` (`Phiên bản: dev-db74b319`, `X-TP-Env: dev-review`, `/web/health` `200`).
- **Migration `tp_core 20.0.1.2.0`:** bảo toàn `54` liên kết nhóm quyền nền cho `6` tài khoản thuộc `Phòng Kinh doanh`, xóa sạch `41` bảng KH-KD (`public_tables: 774 → 733`, `tp_tables: 243 → 202`), `20` cột `kd_*`, `43` `ir_model`, `1,029` `ir_model_fields`, `0` dòng `ir_model_data`/`ir_module_module` của `tp_kd_workspace`, `0` ERROR/CRITICAL/Traceback.
- **Kiểm thử trình duyệt trực tiếp Playwright E2E trên DEV (`27/27 PASS`, Desktop `1440×900` & Mobile `390×844`):**
  - Biên dịch bundle JS/CSS HTTP `200`, `0` lỗi compile, có `TpRelationField`, sạch `tp_kd_workspace/static/`.
  - `consoleErrorsCount = 0`, `pageErrorsCount = 0`, `failedAssetsCount = 0`, `overflowPx = 0` trên toàn bộ 27 điểm kiểm: Trang chủ (+ bật/tắt `Chỉnh sửa trang chủ`, đúng 6 ứng dụng phát hành, sạch thẻ KH-KD), Nhân sự & Hành chính (`Sơ đồ tổ chức`, `Danh sách nhân viên`, chi tiết nhân viên `#57` `Chu Thị Thuỳ Anh` & tab `Hợp đồng lao động` dùng `tp_hr_relation`), Chấm công (`Tổng quan`, `Dữ liệu khuôn mặt`), Văn phòng số (`Thông báo`, `Đề xuất & Phê duyệt`, `Lịch làm việc`, `Đặt phòng họp`), `Lập KH và Báo cáo`, `Việc cá nhân`, `Kho thiết bị`, `CRM` (`223` hồ sơ đối tác + mở chi tiết hồ sơ), popup `Trợ lý AI`.
  - Truy cập URL cũ `/app/khkd/tong-quan` và `/app/ke-hoach-kinh-doanh` hiển thị trang **`TPD Holding · 404`** (*“Không tìm thấy trang hoặc hồ sơ yêu cầu”*) kèm nút **`Về Trang chủ TPD Holding`**, `0` traceback máy chủ.

### 4.2. Biên nhận Phát hành Production (`https://tpdholding.vn` / `tp_tanphat_dev`)
- **Tag & Commit SHA:** `rel-20261221-001` / `db74b319d410cc9bc938e9697736a29e40a6f7cd`
- **Căn cứ ủy quyền:** `USER-STANDING-20261208-TPD-AUTO`
- **Image bất biến & Source Archive:** `tanphat-one-prod:rel-20261221-001` (`471ea9c1ec0d`, archive SHA-256 `74338865C11D70CD26CB0DB39001C0008FD3FD7BB0F5FE152FD5AFB9CE9F783F`, `released_utc = 2026-12-21T07:58:52Z`).
- **Backup Production tự động trước nâng cấp (đã xác thực SHA-256 & TOC):**
  - Đường dẫn: `C:\TANPHAT-backups\prod-env\20261221T145140`
  - `dump_bytes`: `11,119,483` B (`tp_tanphat_dev.dump`)
  - `dump_sha256`: `C9E24BD379D9750DE89AEF44BE830288104CA71BCF962EC286083F8543F28B03`
  - `toc_lines`: `18,059` dòng
  - `filestore_sha256`: `9C3F6145D4882DCDCB9218E93364E7D91E0D5278ED34EE853FCAF90461E4F7C6`
  - `pause_seconds`: `15.43s`
- **Kiểm công khai `https://tpdholding.vn` & Log Production:**
  - `https://tpdholding.vn/web/health`: HTTP `200` (`X-TP-Env: production`, `X-TP-Release: db74b319`, `is_neutralized=false`).
  - `https://tpdholding.vn/dang-nhap`: HTTP `200` (`10,525` B).
  - Bundle JS công khai: `https://tpdholding.vn/web/assets/937dd63/web.assets_web.min.js` → HTTP `200` (`11,110,361` B, có `TpRelationField`, sạch `tp_kd_workspace/static/`).
  - Bundle CSS công khai: `https://tpdholding.vn/web/assets/8dfcfe0/web.assets_web.min.css` → HTTP `200` (`2,255,242` B, `0` lỗi compile CSS).
  - Log nâng cấp & runtime `tp-prod-odoo`: `UPGRADE_ERROR_LINES = 0`, `PROD_ODOO_ERR_COUNT = 0`.

### 4.3. Bảng Đối soát Hậu kiểm SQL Production (`tp_tanphat_dev` — Chỉ đọc)

| Hạng mục / Bảng CSDL | Trước phát hành (PRE) | Sau phát hành (POST) | Chênh lệch | Kết luận |
|:---|---:|---:|---:|:---|
| Tổng bảng `public` (`BASE TABLE`) | `774` | `733` | `-41` | Đúng 41 bảng KH-KD đã gỡ |
| Tổng bảng `tp_%` | `243` | `202` | `-41` | Đúng 41 bảng KH-KD đã gỡ |
| Metadata `ir_model_data` (`module='tp_kd_workspace'`) | `1,643` | `0` | `-1,643` | Sạch 100% metadata mồ côi |
| `ir_module_module` / `ir_module_module_dependency` (`tp_kd_workspace`) | `1` / `5` | `0` / `0` | Đã gỡ sạch | Gỡ hoàn toàn khỏi registry |
| Cột mở rộng `kd_*` trên 5 bảng chuẩn | `20` | `0` | `-20` | Đã xóa sạch không dùng `CASCADE` |
| `hr_department` | `11` | `11` | `0` | Bảo toàn 100% |
| `hr_employee` (nhân sự đang hoạt động) | `46` | `46` | `0` | Bảo toàn 100% (`6` NV Phòng KD nguyên vẹn) |
| `res_users` | `72` | `72` | `0` | Bảo toàn 100% (+ `54` liên kết nhóm nền cho `6` TK KD) |
| `res_partner` (tổng) | `393` | `393` | `0` | Bảo toàn 100% |
| Hồ sơ đối tác CRM (`tp_in_directory=true`) / Liên hệ CRM | `223` / `40` | `223` / `40` | `0` / `0` | Bảo toàn 100% CRM |
| `tp_cham_cong_ngay` | `1,921` | `1,921` | `0` | Bảo toàn 100% |
| `tp_phien_cham_cong` | `974` | `974` | `0` | Bảo toàn 100% |
| `tp_dieu_chinh_cham_cong` | `39` | `39` | `0` | Bảo toàn 100% |
| `tp_du_lieu_khuon_mat` (khuôn mặt SenseFace 7B) | `39` | `39` | `0` | Bảo toàn 100% |
| `tp_su_kien_cham_cong_tho` | `103` | `103` | `0` | Bảo toàn 100% |
| `tp_yeu_cau` | `49` | `49` | `0` | Bảo toàn 100% |
| `tp_thong_bao` | `1` | `1` | `0` | Bảo toàn 100% |
| `maintenance_equipment` | `57` | `57` | `0` | Bảo toàn 100% |
| `calendar_event` | `4` | `4` | `0` | Bảo toàn 100% |
| `project_task` (việc cá nhân) | `51` | `51` | `0` | Bảo toàn 100% |
| `tp_trach_nhiem_phong_kinh_doanh` / `_lich_su_` | `3` / `11` | `3` / `11` | `0` / `0` | Bảo toàn 100% sổ Trưởng phòng dùng chung |
| `tp_bo_cuc_trang_chu` / `tp_lich_su_bo_cuc_trang_chu` | `1` / `2` | `1` / `2` | `0` / `0` | Bảo toàn 100% bố cục Trang chủ |

### 4.4. Hạ tầng Bảo vệ (Kiểm tra Chỉ đọc Trước → Sau) & Phương án Rollback
- **Hạ tầng bảo vệ nguyên vẹn 100%:**
  - Laptop `9router` (`http://localhost:20128/`): `HTTP 307` trước → `HTTP 307` sau (không dừng/chạm).
  - `PAC-PC`: `tp-9router` (`Up 6 hours (healthy)`), `tp-device-gateway` (`Up 6 hours (healthy)`, `http://127.0.0.1:8092/health` → `{"ok": true, "status": "ok", "queue_depth": 0}`), `tp-postgres` (`healthy`), `tp-dev-postgres` (`healthy`), `retail_ai_*` (`healthy`), `vmms` (`Running`), `Get-VM -Name admin` chỉ đọc giống hệt trước/sau (`not found`), ổ `C:` trống `46.58 GB / 200.00 GB`.
- **Lệnh Rollback khẩn cấp (nếu cần khôi phục nguyên trạng bao gồm cả 41 bảng rỗng đã xóa — CHỈ chạy khi có lệnh người dùng):**
  - Do `KD-PRUNE-001` đã xóa 41 bảng rỗng và gỡ `tp_kd_workspace` khỏi `ir_module_module`, nếu muốn khôi phục lại cả addon `tp_kd_workspace` về trạng thái trước phát hành thì cần lùi image về `rel-20261219-001` kết hợp restore bản sao lưu `C:\TANPHAT-backups\prod-env\20261221T145140`:
    ```powershell
    powershell -ExecutionPolicy Bypass -File C:\Projects\TANPHAT-ONE\scripts\tp_env_ctl.ps1 rollback -Target prod -Mode app -ToRelease rel-20261219-001
    # (Trường hợp đặc biệt được người dùng yêu cầu khôi phục cả schema KH-KD từ thời điểm 14:51:40: dùng -Mode data -FromBackup "C:\TANPHAT-backups\prod-env\20261221T145140" -ConfirmDataLoss "CONFIRM-PROD-RESTORE")
    ```
