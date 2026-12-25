# TPD Holding — Sổ quyết định

## DEC-095 — Thu gọn thư mục `addons/` chuẩn Odoo 20 Community: giữ bao đóng khép kín 71 module đang dùng, gỡ 573 thư mục không sử dụng (`ADDONS-PRUNE-001`, `-606.60 MB`, 21/12/2026)

- **Bối cảnh:** Sau khi hoàn tất `KD-PRUNE-001` (`DEC-094`) và `SOURCE-CLEANUP-004`, toàn bộ code & tài liệu riêng của TPD Holding (`custom_addons/` `16.11 MB` + `docs/` `5.67 MB` + `scripts/`/`ops/`/`services/` `~0.6 MB`) chỉ chiếm **`~22.4 MB` (`~1%`)**, trong khi thư mục upstream `addons/` chứa toàn bộ `644` thư mục module Odoo 20 Community (`48,156` tệp = **`1,014.01 MB`**), khiến mỗi worktree và mỗi lần `COPY addons /workspace/addons` khi đóng gói Docker image Production (`Dockerfile.prod`) phải gánh hơn `600 MB` các phân hệ không bao giờ sử dụng (POS, Website, eCommerce, MRP/Sản xuất, Kho vận `stock`, Sự kiện, eLearning, hơn `180` gói kế toán quốc gia `l10n_*` nước ngoài...). Người dùng đã trực tiếp xác nhận và chỉ thị dọn sạch phần module chuẩn không sử dụng này ngày 21/12/2026 với điều kiện **0 ảnh hưởng hệ thống**.
- **Quyết định:**
  1. **Giữ nguyên 100% (byte-for-byte, không sửa bất kỳ dòng code nào bên trong `odoo/` hay các module giữ lại) tập bao đóng khép kín `71` module chuẩn (`12,466` tệp, `407.41 MB`):** bao gồm toàn bộ các module chuẩn đang `installed` cùng đồ thị `depends` bắc cầu trên cả 4 cơ sở dữ liệu (`local:tp_tanphat_dev`, `local:tp_tanphat_test`, `server_dev:tp_tanphat_review`, `server_prod:tp_tanphat_dev`) và 24 addon `custom_addons/tp_*`, cộng toàn bộ Python runtime import (`odoo.addons.*`), namespace kiểm định tiếng Việt (`spreadsheet_account`, `spreadsheet_dashboard_account`, `l10n_vn`) và 7 module helper phục vụ Odoo test loader khi bật `--test-enable` (`payment`, `sale`, `sms`, `account_payment`, `iap_mail`, `payment_stripe`, `payment_mercado_pago`).
  2. **Gỡ bỏ sạch `573` thư mục không sử dụng khỏi `addons/` (`572` module chuẩn không dùng + `1` thư mục i18n mồ côi không có manifest `mrp_subcontracting_repair`):** giảm **`35,690` tệp** và **`-606.60 MB` (`-59.8%` dung lượng `addons/`)**.
  3. **Khả năng khôi phục tức thời:** Toàn bộ 573 thư mục đã gỡ đều là mã nguồn upstream Odoo 20 Community nguyên bản được lưu trong lịch sử Git (tag `rel-20261221-001` / commit `7811329cf`), có thể `git checkout rel-20261221-001 -- addons/<ten_module>` bất cứ lúc nào nếu tương lai mở rộng phân hệ mới.
- **Hệ quả:** Giảm ngay **`~606.6 MB`** trên mỗi working tree (`PAC-PC` `C:\Projects\TANPHAT-ONE` và máy phát triển), giảm **`~607 MB`** ngữ cảnh build Docker và thu gọn trực tiếp kích thước mỗi image bất biến `tanphat-one-prod:<tag>` từ bản `rel-20261221-002` trở đi mà không thay đổi bất kỳ bảng CSDL, phân quyền, bản dịch tiếng Việt hay tính năng nào đang chạy.

## DEC-094 — Gỡ bỏ hoàn toàn phân hệ phần mềm Phòng Kế hoạch - Kinh doanh (`tp_kd_workspace`) và tách sạch phụ thuộc dùng chung (`KD-PRUNE-001`, `tp_core 20.0.1.2.0`, 21/12/2026)

- **Bối cảnh:** Phân hệ phần mềm `Phòng Kế hoạch - Kinh doanh` (`custom_addons/tp_kd_workspace`, 41 bảng CSDL, 20 cột `kd_*` mở rộng, 19 route `/app/khkd/*`, feature `'kd.workspace'`) không còn nằm trong định hướng vận hành và đang có `0` dữ liệu nghiệp vụ bền vững trên cả DEV và Production, nhưng nhiều thành phần dùng chung mang tiền tố lịch sử `kd` (`tp_kd_relation`, `.tp_kd_filter_bar`, `tp.kd.department.role`, `parse_khkd_workbook`) cùng 11 addon đang sống vẫn còn tham chiếu ngược vào `tp_kd_workspace`.
- **Quyết định:**
  1. **Gỡ bỏ sạch 100% phân hệ phần mềm `tp_kd_workspace`:** xóa toàn bộ thư mục `custom_addons/tp_kd_workspace` (98 tệp), 41 bảng CSDL KH-KD, 20 cột mở rộng `kd_*` trên `crm_lead`/`crm_team`/`project_project`/`project_task`/`ir_attachment`, toàn bộ metadata `ir_*`/`res_groups`/`ir_module_module` thuộc `tp_kd_workspace`, thẻ/menu/home catalog/AI tools KH-KD và chuyển mọi URL cũ `/app/khkd/*`, `/app/ke-hoach-kinh-doanh*` về trang `TPD Holding · 404` sạch kèm nút về `/app/trang-chu` (`0` traceback).
  2. **Tách phụ thuộc & bảo toàn 100% thành phần dùng chung + dữ liệu thật:**
     - Chuyển widget bảng con `TpRelationField` sang `tp_web_home/static/src/search/relation_tools.{js,xml,scss}` (đăng ký cả `tp_hr_relation` và bí danh `tp_kd_relation`); giữ nguyên bộ lọc chuẩn `DEC-044` (`.tp_kd_filter_bar*`), sổ bổ nhiệm Trưởng phòng dùng chung `tp.kd.department.role` trong `tp_project`, ứng dụng CRM (`tp_partner` — 223 hồ sơ đối tác + 40 liên hệ + importer 13 sheet `parse_khkd_workbook`), `tp_reporting` (`Lập KH và Báo cáo`) và giữ `tp_contract` (21 bảng, `0` dòng, khóa dưới `'contracts.workspace'` `production=False` tại `/app/hop-dong*`) + `tp_planning_api` để tab Hợp đồng CRM & `/api/v1/contracts` nguyên vẹn `0` lỗi.
     - Bảo toàn nguyên vẹn 100% phòng ban `hr_department(id=18, name='Phòng Kinh doanh')` cùng 6 nhân sự thật (`TP012`..`TP063`), tài khoản, nhóm quyền nền kế thừa, 297 ngày công, 6 khuôn mặt SenseFace 7B, 8 đơn yêu cầu và 5 thiết bị để Lãnh đạo/HR chủ động quyết định trên Sơ đồ tổ chức.
  3. **Migration một lệnh an toàn tuyệt đối (`tp_core 20.0.1.2.0/pre-migrate.py`):** chạy idempotent trước khi nạp registry các addon con, kiểm chứng `0` dữ liệu bền vững & `0` FK ngoài phạm vi, dùng `DROP COLUMN` / `DROP TABLE` tường minh theo thứ tự tô-pô FK (**cấm `DROP ... CASCADE` mù quáng**).
- **Hệ quả:** Giảm `41` bảng vật lý không dùng trên mỗi môi trường, loại bỏ hoàn toàn dây phụ thuộc chéo vào `tp_kd_workspace` trên 12 addon mà không ảnh hưởng bất kỳ tính năng hay dữ liệu thật nào đang chạy. Xem [KD_PRUNE_001_ACCEPTANCE.md](demo/KD_PRUNE_001_ACCEPTANCE.md).

## DEC-093 — Mở rộng chỉnh sửa trực tiếp toàn bộ Trang chủ: Banner, Thanh thẻ chỉ số KPI và đủ 6 khối bố cục (`HOME-LAYOUT-EDIT-002`, `tp_web_home 20.0.5.0.0`, 16/12/2026)

- **Bối cảnh:** Sau khi phát hành `HOME-LAYOUT-EDIT-001` (`DEC-092`), người dùng yêu cầu mở rộng chỉnh sửa trực tiếp cho **toàn bộ thành phần trên Trang chủ** — gồm cả Banner thương hiệu, từng thẻ trên Thanh thẻ chỉ số (`Nhân sự`, `Yêu cầu phê duyệt`, `Công việc`, `Thông báo` ở chế độ Admin và 4 thẻ cá nhân ở chế độ Nhân viên), khối `Công việc hôm nay` và hai khối biểu đồ `Tình hình công việc` / `Tỷ lệ công việc`.
- **Quyết định:**
  1. **Schema v2 tương thích ngược 100% với v1 (`SCHEMA_VERSION = 2`, không đổi lược đồ bảng DB):** `models/home_layout_catalog.py` hỗ trợ đọc/nâng cấp minh bạch cấu hình `v1` → `v2` (`upgrade_legacy_layout_config`). Bổ sung:
     - `banner`: `style` (`full` | `compact`), `title` (văn bản thuần `<= 60`), `subtitle` (văn bản thuần `<= 120`) — chỉ đổi nhãn hiển thị trên Trang chủ, không đổi tên pháp nhân công ty.
     - `kpi_bar`: `columns` (`0` tự động | `2` | `3` | `4`), `size` (`sm` | `md` | `lg`), `cards` (thứ tự, ẩn/hiện, tiêu đề tùy biến `<= 40`, 8 bảng màu WCAG `blue/purple/green/amber/teal/rose/indigo/slate`, 37 biểu tượng SVG nội bộ cho cả 4 thẻ Admin và 4 thẻ Nhân viên). **Tuyệt đối giữ nguyên số liệu thật, công thức đếm, drilldown và tách biệt quyền từ `home_dashboard.py`** (nhân viên chỉ nhận 4 thẻ cá nhân, không bao giờ rò rỉ KPI Admin).
     - `blocks`: mở rộng đủ **6 khối cấp trang** (`banner`, `kpi_bar`, `apps`, `agenda`, `bar_chart`, `donut_chart`) hỗ trợ kéo thả trực tiếp bằng tay nắm `⋮⋮`, mũi tên `↑`/`↓`, đổi tỷ lệ chiều rộng nhanh (`40%`/`50%`/`60%`/`100%`), đổi tiêu đề thuần `<= 60`, bật/tắt phụ đề, chọn kỳ mặc định biểu đồ (`week`/`month`/`quarter`) và số dòng hiển thị `Công việc hôm nay` (`3..10`), ẩn/bật lại mọi khối **trừ `apps`** (bắt buộc hiển thị để không mất đường vào ứng dụng).
  2. **Giao diện chỉnh sửa trực tiếp & Bảo toàn giao diện mặc định:** mỗi trong 6 khối có thanh điều khiển mảnh `.tp-block-edit-bar` và hộp tùy chỉnh hợp nhất `TpHomeSectionInspector` (`InlineErrors` + `saveError`); thanh công cụ bổ sung nút `Bố cục toàn trang` và trình đơn `Đang ẩn N mục ▾` bật lại 1 bấm. Khi chưa tùy biến và không ở chế độ chỉnh sửa, `activeBlockRows()` giữ nguyên cấu trúc 4 hàng CSS Grid cũ của Trang chủ desktop.
  3. **Bảo toàn tuyệt đối phân quyền & phát hành:** giữ nguyên 100% cổng quyền `_tp_is_system_admin()` (`DEC-076` / `DEC-092`), lọc quyền + `release_registry.py` ở backend, khóa tương tranh `pg_advisory_xact_lock`, lịch sử 30 phiên bản và đồng bộ realtime qua Odoo Bus `tp_web_home/layout_updated`.
- **Hệ quả:** Không cần thêm bảng hay cột PostgreSQL mới, triển khai gọn bằng nâng cấp duy nhất `tp_web_home` (`20.0.4.0.0` → `20.0.5.0.0`); bố cục Production mặc định vẫn nguyên trạng cho đến khi Admin tối cao / Admin hệ thống lưu áp dụng.

## DEC-092 — Chỉnh sửa giao diện Trang chủ trực tiếp cho Admin tối cao & Admin hệ thống (`HOME-LAYOUT-EDIT-001`, `tp_web_home 20.0.4.0.0`, 16/12/2026)

- **Bối cảnh:** Lãnh đạo và Admin hệ thống cần sắp xếp trực tiếp các thẻ ứng dụng, gom nhóm kiểu thư mục điện thoại, đổi nhãn/biểu tượng/màu/kích thước thẻ, ghim thêm lối tắt chức năng (như Chấm công, Đặt phòng họp, Yêu cầu phê duyệt) hoặc sắp xếp lại 4 khối Trang chủ ngay trên giao diện Trang chủ, có lưu bền vững trên máy chủ, đồng bộ tức thời giữa thiết bị mà không phá vỡ phân quyền, release guard hay trải nghiệm mặc định ban đầu.
- **Quyết định:**
  1. **Phạm vi quyền tuyệt đối (`DEC-076`):** chỉ **Admin tối cao (`supreme_admin`)** và **Admin hệ thống (`system_admin`)** kiểm qua capability chính thức `_tp_is_system_admin()` (method `res.users._tp_home_can_edit_layout()`) mới thấy nút `Chỉnh sửa trang chủ` và được gọi bất kỳ thao tác quản trị nào (`get_editor_state`, `save_draft`, `discard_draft`, `publish_layout`, `get_revision_preview`, `restore_revision`, `reset_to_default`, `preview_for_role` và ORM `_search`/`read`/`search_read`/`create`/`write`/`unlink`). Admin nghiệp vụ (`admin_level='admin'`) và nhân viên bị chặn tuyệt đối ở backend (kể cả khi giữ `base.group_system` giả lập hoặc gọi RPC trực tiếp). Thu hồi quyền giữa phiên chỉnh sửa lập tức chặn lưu tiếp.
  2. **Bố cục dùng chung theo công ty ∩ Quyền hiện hành ∩ Release Registry:** không cá nhân hóa theo từng nhân viên trong hạng mục này. Lưu tại 2 bảng tiếng Việt tuân thủ `DB-VN-RENAME-001`: `tp.home.layout` (`tp_bo_cuc_trang_chu`, duy nhất 1 bản ghi/công ty chứa `published_json`, `draft_json`, `revision`, dấu kiểm toán) và `tp.home.layout.revision` (`tp_lich_su_bo_cuc_trang_chu`, tối đa 30 phiên bản/công ty, chống trùng hash). Migration ban đầu giữ nguyên 0 bản ghi tùy biến — giao diện mặc định khớp 100% 6 thẻ `NAV_HOME_ORDER` và 4 khối cũ, không tự gom nhóm hay đổi tên hàng loạt.
  3. **Catalog thống nhất & chặn rò rỉ metadata:** `models/home_layout_catalog.py` kế thừa trực tiếp `NAV_GROUPS` + `ir.ui.menu` + `tp_branding/release_registry.py`; phân biệt rõ 5 trạng thái A (khả dụng) / B (không có quyền) / C (chưa phát hành) / D (đã thu hồi khỏi Production) / E (chưa phát triển) — chỉ A được phép ghim. Không lưu numeric menu ID hay URL tự nhập; chỉ dùng stable `target_key` (`nav_group:*`, `nav_section:*`, `menu:*`). Khi render cho từng tài khoản (`get_published_layout`), backend lọc sạch thẻ không đủ quyền/chưa phát hành và loại bỏ nhóm rỗng **trước khi gửi JSON về client** (zero metadata leak).
  4. **Kéo thả mượt gần 60fps & Nhóm 1 cấp:** `HomeDragController` (`home_drag_controller.js`) dùng Pointer Events + bóng kéo GPU `translate3d` trong `requestAnimationFrame` + chuyển vị FLIP (`190ms`) cho thẻ xung quanh, 0 RPC trong lúc kéo, tách rõ click / kéo sắp xếp (vùng rìa) / gom nhóm (giữ `340ms` tại lõi `54%`), tự cuộn mượt gần mép, hỗ trợ cảm ứng (drag handle / giữ), bàn phím (`Alt+Mũi tên` giữ focus), `Esc` hủy và `prefers-reduced-motion`. Nhóm ứng dụng giới hạn 1 cấp (chặn lồng/vòng lặp ở cả client & backend), đổi tên văn bản thuần tối đa 60 ký tự (chặn HTML/JS), biểu tượng/màu lấy từ allowlist thương hiệu đạt tương phản WCAG.
  5. **Nháp, Tương tranh, Lịch sử & Đồng bộ Realtime:** bản nháp lưu riêng biệt không ảnh hưởng nhân viên; `publish_layout` chạy nguyên tử dưới khóa `pg_advisory_xact_lock(761216, company_id)` + `SELECT ... FOR UPDATE` kiểm tra `expected_revision` (chặn ghi đè âm thầm khi 2 admin sửa cùng lúc); phát bus `tp_web_home/layout_updated` để tab/thiết bị khác tự cập nhật không cần F5 và không ghi đè nháp của admin đang chỉnh. Khôi phục bản cũ hoặc Khôi phục mặc định luôn tạo revision mới để bảo toàn khả năng hoàn nguyên.
- **Hệ quả:** Không sửa core Odoo, không thêm dependency ngoài; giữ nguyên toàn bộ link cũ, F5, Back/Forward, mở tab mới, app switcher 9 chấm, nút `Tất cả ứng dụng` và Trợ lý AI; triển khai chỉ cần nâng cấp duy nhất `tp_web_home` (`20.0.3.6.0` → `20.0.4.0.0`).

## DEC-091 — Nơi làm việc văn bản & đồng bộ dùng chung công ty, Sơ đồ tổ chức và quản lý, Tổ chức lại Sidebar Nhân sự & Hành chính, Trang nhóm/Tổng quan và Đếm chờ duyệt Realtime qua Odoo Bus (`WORK-LOC-001`, `ORG-CHART-001`, `HR-NAV-002`, `REQ-REALTIME-001`, 09/12/2026)

- **Bối cảnh:** Màn hình Nơi làm việc trước đây để trường `address_id` trỏ tới `res.partner`, làm dropdown hiển thị danh sách nhân viên/Administrator/liên hệ cá nhân khi nhập địa chỉ; Sơ đồ quản lý cũ thiếu phân cấp lãnh đạo thực tế (nhầm quyền tài khoản admin với chức danh doanh nghiệp) và kiểm tra bất thường cấu trúc; Sidebar `Nhân sự và Hành chính` xếp `Tổ chức` lồng bên trong `Nhân sự` và để `Lương`/`Tuyển dụng`/`Đánh giá` tách rời bên ngoài; số chờ duyệt/badge còn có nguy cơ lệch nguồn đếm, tính cả quyền Admin nghiệp vụ (`admin_level='admin'`) hoặc thiếu cập nhật realtime qua WebSocket khi `tpRequestLiveService` thiếu dependency `"bus_service"`.
- **Quyết định:**
  1. **Nơi làm việc & đồng bộ dùng chung công ty (`tp_organization 20.0.2.5.0`):** giữ cột core `address_id` không bắt buộc (`required=False`, fallback `company.partner_id` ở backend khi cần) để bảo toàn tương thích ORM và dữ liệu/liên hệ cũ; thay hoàn toàn giao diện nhập bằng các trường văn bản thuần `tp_company_shared_address` (tính từ nguồn chuẩn duy nhất `res.company.tp_shared_work_address`) và `tp_specific_address` (địa chỉ riêng của từng chi nhánh/văn phòng). Chỉ `hr.group_hr_manager`, `base.group_system` hoặc Admin hệ thống/Admin được phân quyền hợp lệ mới được sửa nguồn dùng chung (`_tp_can_edit_shared_work_address` kiểm lại trên server trong `ResCompany.write` / `tp_update_shared_work_address` / `_inverse_tp_company_shared_address`); không đổi tên pháp nhân, không ghi đè địa chỉ cá nhân (`location_type='home'`) hay chi nhánh khác. Migration `20.0.2.5.0/post-migrate.py` (`_tp_migrate_legacy_work_locations`) chạy idempotent: trích xuất địa chỉ hợp lệ từ `res.partner` phi cá nhân và gắn cờ `tp_legacy_address_review=True` + `tp_legacy_address_note` cho bản ghi cũ từng trỏ nhầm liên hệ cá nhân/user mà không tự đoán. Mọi thay đổi phát bus `tp_organization/work_info_updated` để làm mới màn hình đang mở mà không reload hay xóa dữ liệu người dùng đang nhập.
  2. **Sơ đồ tổ chức và quản lý (`tp_hr_workspace 20.0.1.28.0`):** `org_chart.py` (`get_org_chart_data`) dựng cây từ quan hệ nhân sự chính thức (`Chủ tịch` đứng đỉnh theo chức danh nếu đã khai báo, hoặc hiển thị rõ ô vị trí Chủ tịch chưa khai báo — tuyệt đối không đôn `Administrator`/Admin hệ thống lên đầu chỉ vì quyền phần mềm; dưới là `Ban Giám đốc` theo cấp bậc chức danh, Giám đốc/Trưởng phòng qua `manager_id`/`tp.kd.department.role`, Phó phòng, nhân viên `parent_id`). Kiêm nhiệm giữ nguyên badge vai trò không đếm trùng tổng nhân sự; quét phát hiện tự quản lý, vòng lặp `parent_id`/phòng ban (`_find_cycles`), quản lý nghỉ việc/hết hiệu lực, sai công ty và mâu thuẫn bổ nhiệm. Người thường đọc từ `hr.employee.public` với whitelist công khai, không lộ lương/hợp đồng/nhật ký quyền; giao diện OWL 3 (`tp_hr_workspace/static/src/org_chart/`) hỗ trợ tìm kiếm, lọc đơn vị, thu/mở nhánh, zoom/fit/reset trên desktop và danh sách phân cấp trên mobile.
  3. **Sidebar `Nhân sự và Hành chính`, Trang nhóm & Tổng quan nhân sự (`tp_web_home 20.0.3.3.0`, `tp_branding 20.0.2.10.0`, `tp_hr_workspace 20.0.1.28.0`):** `NAV_GROUPS` đặt chính xác thứ tự `Trang nhóm` -> `Tổ chức` (`Phòng ban và đơn vị`, `Chức vụ`, `Nơi làm việc`, `Sơ đồ tổ chức và quản lý`, `Danh mục ngân hàng`) -> `Nhân sự` (`Tổng quan nhân sự`, nhóm `Nhân viên`, mục con `Lương`, `Tuyển dụng`, `Đánh giá`) -> `Chấm công`; bỏ trùng bên ngoài, giữ URL cũ tương thích qua `brand_routes`, hỗ trợ accordion/bàn phím/F5/Back/Forward. Trang nhóm phản ánh đúng 3 trụ cột thực theo quyền kèm khối `Cần tôi duyệt` lấy trực tiếp từ backend; Tổng quan nhân sự thống nhất quy tắc đếm với drilldown thật, không trùng CRUD Tổ chức và không lộ dữ liệu nhạy cảm cho nhân viên thường.
  4. **Số chờ duyệt chuẩn & Realtime Bus + Tương tranh (`tp_request 20.0.2.9.0`, `tp_hr_attendance 20.0.4.3.0`):** hợp nhất một nguồn sự thật `tp.request._tp_live_to_approve_ids()` dùng chung cho badge, tab `Cần tôi duyệt`, Trang nhóm và Trang chủ (khóa đúng công ty, loại chính người gửi, khử trùng cặp đơn cầu nối chấm công theo `attendance_correction_id`, loại bỏ Admin nghiệp vụ `admin_level='admin'` trừ khi chính họ là quản lý trực tiếp hợp lệ). Phát bus `tp_request/updated` sau commit trên mọi luồng gửi/duyệt/trả lại/từ chối/rút/gửi lại/chuyển bước/ủy quyền/thùng rác-khôi phục và thay đổi cấu trúc quản lý (`hr_department.py`, `delegation.py`, `attendance_common.py`). Frontend `tpRequestLiveService` (`request_live.js`) khai báo đủ `dependencies: ["orm", "bus_service"]`, dùng debounce/seq đơn điệu chống response đến sai thứ tự, kẹp `>= 0`, và đồng bộ lại khi connect/reconnect/visibility/focus/online kết hợp polling dự phòng ~25 giây. Khóa bản ghi khi duyệt đồng thời để chỉ một chuyển trạng thái hợp lệ được áp dụng và không ghi công/ghi chú 2 lần.
- **Hệ quả:** Không thay đổi DB schema gây mất tương thích với `main`; sẵn sàng triển khai qua DEV/REVIEW (`tpone.tadic.vn`) và phát hành Production (`https://tpdholding.vn`) kèm nâng cấp 9 module liên quan (`tp_organization`, `tp_hr_workspace`, `tp_web_home`, `tp_branding`, `tp_request`, `tp_hr_attendance`, `tp_admin_delegation`, `tp_data_admin`, `tp_enterprise_ops`).

## DEC-090 — Quyền quản trị dữ liệu cho Admin hệ thống tối cao & Admin hệ thống: Thùng rác, Khôi phục, Xóa vĩnh viễn có bảo toàn hiệu lực (`tp_data_admin 20.0.1.0.0`, DATA-ADMIN-001, 08/12/2026)

- **Bối cảnh:** Nhiều bảng lịch sử (lịch sử sửa công/đối chiếu, nhật ký nguồn, kết quả chọn nguồn, lịch sử nhập file, lịch sử duyệt đơn) bị guard chặn xóa tuyệt đối, kể cả với Admin tối cao; xóa dữ liệu nghiệp vụ không có thùng rác, không lý do, không nhật ký và có rủi ro làm công quay về số cũ khi xóa nguồn hiệu lực.
- **Quyết định:**
  1. Chỉ cấp `supreme_admin` và `system_admin` (năng lực chính thức `tp_admin_delegation`, kiểm lại trên server mỗi lần gọi, khóa dòng ủy quyền, theo công ty) được dùng luồng mới. Cấp `admin`, Trưởng phòng, HR, nhân viên giữ nguyên quyền cũ; không dựa login/ID/`base.group_system`/context.
  2. Addon riêng `tp_data_admin`: một dịch vụ `tp.data.admin` (preview → execute có digest, lý do bắt buộc, khóa `NOWAIT`, khóa đồng bộ ENTI, `operation_key` chống bấm đúp, tối đa 200/lô) + adapter đăng ký tường minh cho từng model; không monkey-patch `BaseModel`, không `sudo().unlink()` model tùy ý. Danh sách model cấm (tài khoản, nhóm, ủy quyền, ACL/rule, metadata `ir.*`, secret/API key/passkey, nhật ký quản trị).
  3. Xóa mặc định = **Thùng rác** (`tp.data.trash`, lưu trữ/ẩn có người/lúc/lý do/ảnh hưởng); **Xóa vĩnh viễn** là hành động riêng, phân tích phụ thuộc, gõ `XÓA VĨNH VIỄN` + lý do, không DROP/CASCADE ngoài kiểm soát, không xóa blob còn dùng. Không dọn tự động theo lịch, không xóa dữ liệu khi cài/nâng cấp.
  4. Chấm công: tách **ghi chú hiển thị** khỏi **nguồn hiệu lực**. Ẩn lịch sử chỉ bật cờ hiển thị; xóa vĩnh viễn bản đã duyệt phải tạo bản mang hiệu lực (carrier) và so dấu vân tay kết quả ngày trước/sau (lệch → rollback). "Xóa công ngày" dùng luồng tombstone `clear_day` có sẵn; "Hoàn tác công" là thao tác riêng có xem trước và kiểm kỳ khóa. ENTI không tạo lại ngày đã xóa.
  5. Bảng tổng hợp/SQL/computed không sửa trực tiếp; Nhân viên (HR-DELETE-010), Thông báo (Thu hồi), Thiết bị giữ luồng sẵn có.
- **Hệ quả:** Nhật ký `tp.data.admin.log` bất biến cho mọi thực thi của admin; lần gọi trái phép chỉ ghi cảnh báo log máy chủ. Rollback phải gỡ addon trước khi lùi image (runbook `DATA_ADMIN_001_DEPLOY_AND_ROLLBACK.md`).

## DEC-089 — Tổng quan chấm công tự chuyển ngày theo giờ Việt Nam và hiển thị liên tục nhiều ngày (`tp_hr_attendance 20.0.4.2.0`, ATT-OVERVIEW-ROLLOVER-001, 08/12/2026)

- **Bối cảnh:** Khi mở `Tổng quan chấm công` qua nửa đêm (`00:00` `Asia/Ho_Chi_Minh`), dashboard vẫn giữ ngày hôm trước cho tới khi F5 do `dashboard.load()` ghi đè `state.date = data.date` còn `dashboard.params()` gửi cố định `date: state.date`, đồng thời `goToday()` đọc `this.data?.today` đã cũ và `useAttendanceLive` chưa có cơ chế bắt mốc chuyển ngày, wake sau sleep/offline, tách trạng thái nguồn ENTI với thời điểm làm mới màn hình hay cảnh báo hết phiên/mất mạng cho màn hình treo liên tục.
- **Quyết định:**
  1. **Trạng thái tường minh `followCurrent` vs ngày/khoảng cố định:** mặc định `day`/`week`/`month` bật `followCurrent = true` và gửi `date: ""`, `follow_current: true` để backend luôn neo theo `today` hiện tại ở múi giờ nghiệp vụ; bấm `Hôm nay` (`goToday()`) hoặc `Đặt lại` khôi phục `followCurrent = true` mà không đọc `this.data?.today` cũ. Chọn ngày lịch sử, bấm `<` / `>`, bấm cột biểu đồ ngày, chọn tháng hoặc `Khoảng ngày` đặt `followCurrent = false` và giữ nguyên phạm vi qua nửa đêm; không suy ý định từ `date === today` và không ghi ngày trả về làm mất `followCurrent`.
  2. **Giờ chuẩn từ server (`Asia/Ho_Chi_Minh`):** bổ sung `local_now()` (`attendance_common.py`) và `_tp_now_utc()` / `_tp_business_tz()` / `_tp_server_clock()` (`attendance_overview.py`) trả metadata `server_time` (`tz`, `today`, `now_iso`, `now_label`, `now_ms`, `next_day`, `next_midnight_ms`, `ms_until_next_day`) tương thích ngược API; không suy ngày Việt Nam từ `new Date().toISOString()`. Bảng tuần/tháng/năm tự tiến sang kỳ mới khi `followCurrent = true`.
  3. **Chuyển ngày, wake, tương tranh & popup:** mở rộng `useAttendanceLive` (`live.js`) theo hướng tương thích ngược cho `board.js`, `mine.js`, `sources.js` (không ép màn khác tự đổi lọc): hẹn giờ qua mốc `nextMidnight` (trần 6h tránh tràn 32-bit timer), kiểm `shouldRollover()` trên polling 4s hiện hành (không tăng tần suất gọi ENTI từ trình duyệt), lắng nghe `visibilitychange`, `focus`, `pageshow`, `online`/`offline` và `BUS:CONNECT`/`RECONNECT`/`DISCONNECT`; dọn sạch timer/listener/Chart instance khi unmount; bảo toàn cờ `pendingRollover` nếu đang tải hoặc xuất Excel và chạy ngay sau `finally`, nhưng **tuyệt đối không tự flush lặp khi đang có lỗi kết nối (`failures > 0`)** — backoff mũ giới hạn tới `MAX_SILENT_FAILURES = 6`. `dashboard.js` chặn response cũ trả chậm (`request` + `server_time.now_ms`/`today`), reset `page = 1` khi kỳ tự đổi (giữ lọc phòng ban/tìm kiếm/pageSize), đóng băng phạm vi `exportExcel()` lúc bấm nút, cập nhật đồng thời `GroupDialog` theo rollover và giữ nguyên ngày đích/nháp chưa lưu của `AdminEditDayDialog` / `AdminDeleteDayDialog`.
  4. **Màn hình treo liên tục & bảo toàn dữ liệu:** tách rõ `Màn hình cập nhật` (`screenUpdatedAt`) với `Nguồn chấm công` (`sourceStatus` theo health ENTI, không suy mất kết nối từ việc lúc `00:00` chưa ai chấm công), hiển thị banner cảnh báo khi mất mạng/lỗi mà giữ nguyên nhãn ngày cũ, hiển thị banner `Phiên đăng nhập đã hết hạn` / `Không còn quyền truy cập` kèm nút `Đăng nhập lại` (không trắng trang, không bỏ kiểm tra quyền). Không tự `window.location.reload()`, không tạo cron 00:00 xóa/sửa công cũ, ưu tiên tài khoản chỉ xem cho màn hình trình chiếu.

## DEC-088 — Đổi thương hiệu hiển thị sang "TPD Holding", gộp Lập KH và Báo cáo còn 2 mục và gỡ Hội đồng quản trị (BRAND-TPD-001 & NAV-GROUPS-003, 08/12/2026)

- **Nguồn quyết định:** Yêu cầu trực tiếp điều chỉnh thương hiệu hiển thị và danh mục ứng dụng (`BRAND-TPD-001`, `NAV-GROUPS-003`).
- **Quyết định:**
  1. **Thương hiệu hiển thị thống nhất `TPD Holding`:** rà soát và thay thế *TANPHAT ONE* / *TP ONE* trên đăng nhập/đăng xuất, Trang chủ, navbar/breadcrumb/menu 9 chấm/Tất cả ứng dụng, tiêu đề tab, manifest PWA, thẻ meta OG/Twitter, trang 404/chưa phát hành, Trợ lý AI (`Trợ lý AI TPD Holding`), tiêu đề/header/footer báo cáo và file xuất mới, và tên hiển thị addon. Thay thế artwork building banner (`home_banner_art.webp` 1212×208) và logo đầy đủ (`tp_logo_full.png` 900×885) mang nhận diện `TPD Holding`. Giữ nguyên namespace `tp_*`, model, XML ID, API contract, DB (`tp_tanphat_*`), domain (`tpdholding.vn`, `tpone.tadic.vn`), tên pháp lý công ty (`Tan Phat Development`), license header và `'author': 'Tan Phat JSC'`.
  2. **Bỏ hoàn toàn dòng giới thiệu phụ trên banner Trang chủ:** xóa hẳn `.tp-banner-sub` (*"Hệ thống quản trị nội bộ TANPHAT ONE"*), chỉ giữ `"Chào mừng trở lại, <tên>!"` và tinh chỉnh chiều cao/padding banner gọn trên desktop và mobile.
  3. **Gộp `Lập KH và Báo cáo` thành 2 mục ngang hàng:** chỉ còn **Lập kế hoạch mục tiêu** (`plans`: gồm Tổng hợp + bộ lọc Mục tiêu quý → Kế hoạch tháng → Kế hoạch tuần giữ phân cấp Q→M→W) và **Báo cáo** (`reports`: Tổng quan, Báo cáo cá nhân/phòng ban/công ty, Theo dõi và duyệt/chỉ đạo, Cấu hình mẫu & lịch). Badge còn `2` (không còn `5`). Ánh xạ sạch các route/section cũ (`/muc-tieu-quy`, `/ke-hoach-thang`, `/ke-hoach-tuan`, `/theo-doi-duyet`) vào 2 mục mới qua `brand_routes` & `LEGACY_NAV_SECTION_MAP`. Giữ gate `reporting.workspace` (`production=False`) và không đụng diff `custom_addons/tp_reporting/*` đang phát triển ở phiên khác.
  4. **Gỡ bỏ hoàn toàn `Hội đồng quản trị`:** bỏ khỏi Trang chủ, catalog (`NAV_GROUPS`/`NAV_HOME_ORDER`), App Switcher, tìm kiếm, sidebar, 4 client action `action_nav_board*` và 4 brand routes (`/app/ung-dung/hoi-dong-quan-tri*`). Truy cập URL cũ hiển thị trang `TPD Holding · 404` kèm nút quay về Trang chủ (không traceback, không trắng trang). Giữ `14` action `action_nav_*` (3 hub + 11 section).
  5. **Cân bằng lưới 5 ứng dụng chính trên Trang chủ:** `Nhân sự và Hành chính`, `Văn phòng số`, `Lập KH và Báo cáo`, `Việc cá nhân`, `Kho thiết bị` (giữ nút phụ `Tất cả ứng dụng`). Bố cục `3+2` trên desktop (`>=1025px`), `2+2+1` full-width ô cuối trên tablet/mobile (`381–1024px`) và `1` cột ở `<=380px`, không còn ô trống thừa. Giữ nguyên sidebar cũ của `e64248d9` và icon Trợ lý AI lấp lánh.
- **Triển khai theo phạm vi cho phép:** kiểm thử local trên `tp_tanphat_test` và đẩy **chỉ lên DEV/REVIEW (`127.0.0.1:8079`)** để nghiệm thu trước khi có lệnh phát hành Production riêng.

## DEC-087 — Trang nhóm theo ảnh tham chiếu và phát hành khi hoàn tất (NAV-GROUPS-002, 08/12/2026)

- **Nguồn quyết định:** Người dùng trực tiếp yêu cầu “thiết kế giao diện Trang nhóm đúng y hệt như này giúp tôi làm xong thì đẩy lên tpdholding”, kèm ảnh mẫu 1672×941.
- **Điều chỉnh trực tiếp tiếp theo:** Người dùng yêu cầu “thanh side bar thì vẫn giữ nguyên như cũ ko cần chỉnh sửa, tôi muốn chỉnh icon AI thôi còn đâu side bar giữ nguyên”. Vì vậy giữ nguyên sidebar và header/khung điều hướng trước NAV-GROUPS-002; chỉ thay SVG Trợ lý AI trong sidebar.
- **Thực hiện:** Giữ native Odoo và catalog của DEC-086, thay hình thức phần nội dung Trang nhóm theo mẫu, dùng chính artwork trang trí sạch chữ từ ảnh. Nội dung, mục chức năng, trạng thái và badge theo tài khoản thật; không cố định số thông báo hay tên Administrator từ ảnh.
- **Phạm vi phát hành đã cho phép:** Riêng UI này sau kiểm phù hợp, phát hành cô lập từ Production `rel-20261208-002` / `985d5ee4`. Giữ DEC-085 và các chức năng chưa được duyệt; không kèm DEC-083 hoặc code Reporting đang làm dở. Không đổi quyền/dữ liệu/model/workflow, không chép database DEV sang Production.
- **Đã phát hành:** Production `rel-20261208-003` / `e5d1fbf47943fef03e01922ae53d83c93baa34ca`, image `tanphat-one-prod:rel-20261208-003`, sau kiểm DEV cuối `e64248d9`; backup, snapshot/HTTP/log/VPS/container đạt theo `CHG-20261208-006`. Giữ sidebar/header cũ, chỉ SVG AI mới; UI Production kiểm trên phiên Administrator sẵn có ở `1047×713`, nghiệm thu hình thức/vai trò vẫn riêng.
- **Kiểm và bàn giao:** [Đặc tả](ui/NAV_GROUPS_002_REFERENCE_UI.md); phân biệt kiểm harness, tích hợp Odoo và phản hồi hình thức của người dùng. Trạng thái phát hành thực tế ghi trong PROJECT_STATUS/CHANGELOG.

## DEC-086 — Sáu ứng dụng Trang chủ, một nguồn cấu hình điều hướng và sidebar nhóm dạng accordion (NAV-GROUPS-001, 08/12/2026)

- **Bối cảnh:** Trang chủ có nhiều ô trùng chức năng (Nhân sự, Chấm công, Thông báo, Lịch, Yêu cầu phê duyệt đứng riêng). Mỗi ứng dụng có sidebar riêng, nên khi ghép thành nhóm dễ thành sidebar lồng nhau. Ô Trang chủ, menu 9 chấm, tìm kiếm và breadcrumb mỗi nơi tự dựng danh sách riêng.
- **Quyết định:**
  1. Trang chủ có sáu ứng dụng: **Nhân sự và Hành chính**, **Văn phòng số**, **Lập KH và Báo cáo**, **Hội đồng quản trị**, **Việc cá nhân**, **Kho thiết bị**. “Tất cả ứng dụng” là điều hướng phụ.
  2. `tp_web_home/static/src/navigation/nav_catalog.js` (`NAV_GROUPS`) là nguồn duy nhất cho ô Trang chủ, menu 9 chấm, tìm kiếm, sidebar nhóm, breadcrumb và nhãn trạng thái.
     - Trạng thái gồm Đang sử dụng / Chưa phát hành (theo `release_registry`) / Chưa phát triển (không có nguồn chức năng).
     - Quyền vẫn lấy từ cây menu đã lọc ở backend.
  3. Mỗi nhóm có một sidebar accordion (`TpGroupSidebar`). Sidebar riêng của ứng dụng con tắt khi ứng dụng thuộc nhóm. Addon đóng góp badge và ánh xạ màn hình qua `registry.category("tp_nav_adapters")`.
  4. Trang nhóm và trang trạng thái là 21 `ir.actions.client` tĩnh (`tp_web_home.action_nav_*`, route `/app/ung-dung/...`, mục release `home.navigation_groups`).
     - Không gọi API, không có số liệu giả.
     - Hội đồng quản trị chỉ là khung “Đang chuẩn bị”, không suy luận thành viên, không cấp quyền.
  5. **Đặt phòng họp** dùng lại `calendar.event` + `tp.meeting.room` và kiểm tra trùng phòng hiện có (`tp_personal_tools.action_meeting_room_booking`), thuộc `personal_tools.calendar`.
  6. Giữ XML ID, action, model, URL cũ; không đổi model/ACL/record rule; không khôi phục KH-KD hay Trao đổi trên Production; không đưa code Reporting đang làm sang Production.
- **Hệ quả:** Thêm ứng dụng hoặc mục mới chỉ cần khai báo trong `NAV_GROUPS` (và `release_registry` nếu cần gate). Chi tiết: [NAV_GROUPS_001_DESIGN.md](ui/NAV_GROUPS_001_DESIGN.md).

- **Đã phát hành Production (08/12/2026, CHG-20261208-003):** Theo lệnh trực tiếp “deploy tpd”, phát hành cô lập `rel-20261208-002` / `985d5ee4715574429ab9de64ce0e3d278327bd99` qua `release-prod`, image `tanphat-one-prod:rel-20261208-002`, backup `C:\TANPHAT-backups\prod-env\20261208T112842`. Cờ `-Modules` gồm đúng 7 module NAV; Odoo tự nạp/cập nhật thêm 7 module phụ thuộc (xem biên nhận). Trong các số đếm SELECT trước/sau, chênh lệch là `+21` client action, `+1` menu và `+1` act_window; số bản ghi nghiệp vụ/ACL/nhóm/liên kết quyền giữ nguyên. HTTP đúng SHA và log không có ERROR/CRITICAL/Traceback; VPS `admin` Running, uptime liên tục, tài nguyên giữ nguyên. Nghiệm thu giao diện Production sau đăng nhập và kiểm theo vai trò còn chờ người dùng; không mở lại các feature bị thu hồi ở DEC-085.

## DEC-085 — Thu hồi `kd.workspace` & `personal_tools.discuss` trên Production + Hoàn thiện `Việc cá nhân` & `Lịch làm việc` trên cả DEV và Production (`PERSONAL-TOOLS-001` / `REL-PRUNE-002`, `rel-20261208-001`, 08/12/2026)

- **Bối cảnh:** Sau `DEC-084` (`REL-PRUNE-001`), catalog từng gộp `Việc cá nhân`, `Lịch làm việc`, `Trao đổi` vào chung một feature `personal_tools.workspace` và vẫn để `kd.workspace` mở trên Production. Ngoài ra trên dữ liệu Production thật (`tp_tanphat_dev`), 12/12 tài khoản nội bộ đang hoạt động đều không gắn nhóm `base.group_user_regular`, khiến menu gắn cứng `group_user_regular` không hiển thị đồng đều nếu không chuẩn hóa về `base.group_user`.
- **Quyết định:**
  1. **Tách feature trong `custom_addons/tp_branding/release_registry.py` (`RELEASE_CATALOG_VERSION='2026.12.07-personal-tools-rel-prune-002'`):** thay thế `personal_tools.workspace` bằng `personal_tools.todo` (`production=True`), `personal_tools.calendar` (`production=True`) và `personal_tools.discuss` (`production=False`, `dev_review=True`); đồng thời chuyển `kd.workspace` sang `production=False`, `dev_review=True`.
  2. **Thu hồi đồng bộ trên Production (`https://tpdholding.vn`):** ẩn toàn bộ điểm vào KH-KD & Trao đổi trên Trang chủ, menu 9 chấm, Tất cả ứng dụng, sidebar, tìm kiếm toàn cục, tab Trao đổi trong chuông thông báo, nút chia sẻ/mở Trao đổi, route `/app/khkd/*`, `/app/hop-dong/*`, `/app/danh-muc-hang-muc/*`, `/app/ca-nhan/trao-doi`, `/odoo/discuss`, action/RPC chuyên biệt và trích dẫn/tool AI (`ai_tools.py`) cho mọi vai trò gồm Admin hệ thống và Admin tối cao; trang URL bị chặn hiển thị thông báo rõ và nút quay về `/app/trang-chu` (không trắng trang, không traceback). Không uninstall addon hay xóa dự án, hợp đồng, kênh, tin nhắn, mail/bus, thông báo chuông hay lời mời lịch; DEV (`dev_review`) giữ nguyên cả hai workspace theo RBAC.
  3. **Hoàn thiện `Việc cá nhân` (`tp_personal_tools 20.0.2.1.0`) & `Lịch làm việc` trên cả DEV và Production:** chuẩn hóa quyền menu `project_todo.menu_todo_todos` và `calendar.mail_menu_calendar` sang `base.group_user`, giữ việc KH-KD được giao hiển thị trong `Việc cá nhân` theo RBAC và liên kết hai chiều Task ↔ Calendar qua bảng trung gian `tp_personal_calendar_task_rel` / `tp_task_link_ids`, chú giải 6 nhóm màu, vạch giờ hiện tại (`nowIndicator`), lớp hạn việc tùy chọn chỉ đọc, chọn nhiều việc liên kết trong dialog `+ Tạo lịch`, kiểm tra trùng phòng họp và xóa sự kiện lặp an toàn (`self_only` / `future_events` / `all_events`).
  4. **Phát hành cô lập:** code chỉ tách 37 file của task vào `dev` (`bfc8a5d2`), cherry-pick cô lập lên `main` (`99a88d6b`, bỏ qua hoàn toàn `DEC-083` `69cf6772` / `tp_reporting`), gắn tag `rel-20261208-001` và chạy `release-prod` sau khi backup Production tại `C:\TANPHAT-backups\prod-env\20261208T092416`.

## DEC-084 — Thu gọn bản phát hành Production (`https://tpdholding.vn`): tách trạng thái phát hành khỏi phân quyền (`tp_branding 20.0.2.9.0+`, REL-PRUNE-001, 07/12/2026)

**Người dùng yêu cầu trực tiếp** thu hồi khỏi giao diện và phạm vi sử dụng chính thức trên **Production (`https://tpdholding.vn`)** các module, thẻ phòng ban khung và chức năng con chưa hoàn thiện hoặc chưa phát hành, đồng thời giữ nguyên 100% source, bảng dữ liệu, addon đã cài, phân quyền nhóm, dữ liệu phòng ban/nhân sự/hồ sơ thật và khả năng kiểm thử/review trên **DEV/REVIEW (`127.0.0.1:8079`)**:

- **Một nguồn sự thật duy nhất cho trạng thái phát hành (`tp_branding/release_registry.py`, `RELEASE_CATALOG_VERSION='2026.12.07-rel-prune-001'`):**
  - Mọi chức năng chỉ hiển thị và chạy được khi đồng thời thỏa **(1) `production=True`** (theo `is_dev_review_env(env)` phía máy chủ, tuyệt đối không tin HTTP header `Host` hoặc CSS/tên hiển thị) và **(2) người dùng có quyền backend hợp lệ (RBAC)**. Không tự cấp/thu nhóm quyền để làm menu biến mất; Admin hệ thống và Admin tối cao cũng không tự thấy chức năng chưa phát hành.
  - Phủ đồng bộ toàn bộ điểm vào: menu máy chủ `ir.ui.menu` (`_visible_menu_ids`, `load_menus`, `base.menu_management` riêng cho `base.group_system`, `DelegationMenus`), session (`session.tp_release`), lưới Trang chủ (`tp_web_home/static/src/home/home_catalog.js`, sắp xếp lại 0 ô trống, bỏ thẻ `Sắp ra mắt`, nút `Tất cả ứng dụng` chỉ mở danh sách đã lọc và ẩn hoàn toàn khi không còn mục ẩn), Tìm kiếm toàn cục (`search_tp_home_global`), Menu 9 chấm (`app_switcher.js`), router & client guard (`release_guard.js`, `router_patch.js`, `webclient_patch.js` → màn hình `"Chức năng này chưa được phát hành."` + `"Về Trang chủ TANPHAT ONE"`), AI citation/tools (`ai_tools.py`, kèm nút 1 chạm header `Nguồn kiến thức (Nội quy)` cho Admin trên AI Drawer), và backend HTTP/RPC guard (`release_guard.py`, `tp_reporting/controllers/export.py`, `tp_enterprise_governance`, `tp_enterprise_ops`, `tp_digital_office`, `tp_hr_workspace`).
- **Tách theo chức năng con & bảo toàn model dùng chung:** giữ nguyên **11 nhóm tính năng đã vận hành** (Trang chủ, Đăng nhập/Bảo mật, Nhân sự & Phòng ảo, Chấm công & ENTI, Yêu cầu phê duyệt, Kho thiết bị văn phòng, Văn phòng số — đổi nhãn **Thông báo nội bộ**, Trợ lý AI & Kho Nội quy, Công cụ cá nhân, Kế hoạch Kinh doanh/Hợp đồng/Nghiệm thu, Quản trị kỹ thuật) và thu hồi **10 nhóm chưa phát hành** (5 thẻ phòng ban khung, `"Phòng ban của tôi"`, Biên bản họp, Báo cáo doanh nghiệp & ủy quyền, Điều hành lãnh đạo/WBS-CPM/Hồ sơ NAS, Tuyển dụng, Đối soát lương, Thiết bị khảo sát, điểm vào nền trùng lặp cũ `tp_core.menu_platform`, và 12 nhóm menu/action Odoo mặc định). Các model dùng chung (`project.project`, `project.task`, `hr.department`, `maintenance.equipment`, `tp.meeting.room`, `tp.announcement`, `/web/content/*`) không bị chặn toàn cục.
- **Tương thích Odoo 20 & Rollback không mất dữ liệu:** sửa toàn bộ truy cập `ir.config_parameter` của `tp_branding` sang native Odoo 20 `get_str`/`set_str` và xóa cả ormcache `'default'` + `'stable'` khi cập nhật `tp_env.mode` / `tp_release.production_overrides` / `database.is_neutralized`. Phát hành cô lập lên `main` bằng cherry-pick riêng commit `REL-PRUNE-001` (không gộp `DEC-083` `69cf6772`). Xem [Danh mục phát hành Production](operations/TP_PRODUCTION_FEATURE_CATALOG.md) và [Runbook triển khai & rollback](../ops/runbooks/REL_PRUNE_001_DEPLOY_AND_ROLLBACK.md).

## DEC-083 — Ghi chú đơn chấm công đã duyệt đồng nhất trên Bảng chấm công Web và File Excel (`tp_hr_attendance 20.0.4.0.18`, `tp_request 20.0.2.7.1`, ATT-APPROVED-NOTES-EXCEL-001, 07/12/2026)

**Người dùng yêu cầu trực tiếp** hiển thị ghi chú rõ ràng, tự động, thống nhất từ **một nguồn dữ liệu backend duy nhất** cho các đơn chấm công đã duyệt đang có hiệu lực (Nghỉ phép cả ngày/nửa ngày/nhiều ngày, Xin đi muộn, Xin về sớm, Công tác/Làm ngoài VP, Tăng ca, Đổi ca/Làm bù) trên cả giao diện web chấm công lẫn tệp Excel xuất ra:

- **Một nguồn ghi chú chuẩn duy nhất ở backend (`attendance_export.py`, `attendance_overview.py`, `attendance_day.py`):**
  - Hợp nhất logic sinh ghi chú vào `compose_day_note_entries()` / `compose_day_note()` và `person_note()`, được tái sử dụng đồng nhất bởi `tp_sheet` (Ngày/Tuần/Tháng/Khoảng ngày), `_tp_person_data` (`PersonDialog`), `_tp_mine_dataset` (`Công của tôi`), `tp_overview`, `tp_overview_group`, `tp_export_sheet` và `tp_export_mine` — không ghép chuỗi thủ công ở frontend hay lưu cục bộ `localStorage`.
  - Định dạng tiếng Việt chuẩn ngắn gọn, gắn đúng nhân viên, ngày, phạm vi, `request_id`, `version`: `"Nghỉ phép đã duyệt — cả ngày"`, `"Nghỉ phép đã duyệt — buổi sáng"`, `"Nghỉ phép đã duyệt — buổi chiều"`, `"Nghỉ phép đã duyệt — cả ngày (sáng + chiều)"`, `"Xin đi muộn đã duyệt: đến HH:MM, cho phép M phút"` (kèm thực tế / trong hạn mức / vượt hoặc `(chưa chấm vào)` mà **tuyệt đối không điền giờ dự kiến thành giờ vào thực tế**, không tạo giờ vào/ra giả, không đổi nửa ngày nghỉ thành cả ngày, và đơn nghỉ nhiều ngày chỉ gắn trên ngày làm việc thực sự theo lịch).
  - Bổ sung trường `manual_note` trên `tp.hr.attendance.day` để bảo toàn ghi chú thủ công/nguồn khác khi duyệt, vô hiệu lực, tải lại hay đồng bộ ENTI; khử trùng theo `(source, request_id, version, handler_kind, scope)` và văn bản chuẩn hóa để không bao giờ lặp dòng.
  - Chỉ đơn `approval_state == 'approved'` đang hiệu lực mới hiển thị là đã duyệt; `draft`/`pending`/`returned`/`rejected`/`withdrawn`/`invalidated` không hiển thị là đã duyệt; khi vô hiệu lực chỉ gỡ đúng ghi chú từ quyết định đó, giữ ghi chú khác và lịch sử kiểm toán. Mở rộng `_tp_notify_attendance_bus()` phát đủ toàn bộ dải ngày bị ảnh hưởng để màn hình đang mở tự cập nhật live không cần đăng xuất.
- **Hiển thị đồng bộ trên Web & Xuất Excel đơn giản, chống tràn, an toàn công thức:**
  - Bổ sung cột **Ghi chú** nhất quán trên **Bảng chấm công** (`board.xml` desktop + thẻ mobile `o_tp_att_mcard_note`), **Công của tôi** (`mine.xml` desktop + mobile card), **Chi tiết nhân viên** (`parts.xml`), **Tổng quan chấm công** (`dashboard.xml`) và **Hộp nhóm** (`group_dialog.js`); đồng thời khắc phục lỗi hiển thị `row.late_request.approved_minutes` (trước đây đọc nhầm `.minutes`).
  - Xuất Excel (`Report`) giữ nguyên bố cục đơn giản, tái sử dụng đúng một cột **Ghi chú** (không tạo cột ghi chú trùng): chế độ 1 ngày hiển thị trực tiếp ghi chú của ngày đó; chế độ nhiều ngày tổng hợp theo đúng thứ tự thời gian kèm tiền tố `dd/mm:` (ví dụ `05/12: Nghỉ phép đã duyệt — cả ngày.`) và **chỉ lấy đơn nằm trong khoảng ngày đang xuất**; tính động độ rộng (`38..56`) trước khi tính chiều cao dòng tiếng Việt (`14.5pt`/dòng, `wrap_text=True`) chống cắt chữ; gia cố `xlsx_safe()` chặn công thức Excel (`=`, `+`, `-`, `@`, kể cả có khoảng trắng đầu dòng).
- **Quyền riêng tư & bảo mật:** loại hoàn toàn `title`, `description`, lý do nhạy cảm, `leave_handover_note`, `ot_work_content` và tên tệp đính kèm khỏi mọi payload bảng công chung và tệp Excel xuất ra; xuất bảng công chung giữ nguyên kiểm quyền `AccessError` tại backend.
- **Phát hành theo `DEC-077`:** đã triển khai & xác minh lên **DEV/REVIEW (`tp-dev-odoo`, `127.0.0.1:8079`, `tp_tanphat_review`, commit `69cf6772`)**; giữ nguyên **PRODUCTION (`https://tpdholding.vn`, `rel-20261207-001` / `d7b5817a`)** chờ nghiệm thu và lệnh **`"deploy tpd"`**. Xem [biên bản nghiệm thu](demo/ATT_APPROVED_NOTES_EXCEL_001_ACCEPTANCE.md).

## DEC-082 — Mục “Yêu cầu” thống nhất trong Chấm công cho đủ 8 loại đơn chấm công & định tuyến bắt buộc qua Quản lý trực tiếp (`tp_request 20.0.2.7.0`, `tp_hr_attendance 20.0.4.0.17`, `tp_branding 20.0.2.9.0`, `tp_hr_workspace`, ATT-REQUEST-HUB-001, 07/12/2026)

**Người dùng yêu cầu trực tiếp** hợp nhất toàn bộ các đơn liên quan đến chấm công vào một mục **Yêu cầu** rõ ràng ngay trong phân hệ **Chấm công** (`/app/cham-cong/yeu-cau`, giữ tương thích các đường dẫn cũ `/app/cham-cong/don-cua-toi`, `/app/cham-cong/can-duyet`, `/app/cham-cong/da-xu-ly`) trên một nguồn sự thật duy nhất `tp.request`:

- **Bắt buộc Quản lý trực tiếp cho mọi cấp gửi đơn (thay thế fallback không có QLTT của `DEC-080` và mở rộng quy định `DEC-061` cho phiếu điều chỉnh/bổ sung công):**
  - Bất kỳ ai gửi đơn chấm công — **Nhân viên, Trưởng/phó phòng, Admin nghiệp vụ, Admin hệ thống, Admin tối cao** — đều bắt buộc phải có **Quản lý trực tiếp** hợp lệ từ dữ liệu HR chính thức (`hr.employee.parent_id` ưu tiên; dự phòng `hr.department.manager_id` chỉ khi `parent_id` trống và trưởng phòng không phải chính người gửi).
  - Nếu hồ sơ thiếu / tự trỏ / bị khóa / lưu trữ / khác công ty Quản lý trực tiếp: **cho phép lưu bản Nháp**, nhưng **chặn cứng gửi duyệt ở cả giao diện lẫn backend** kèm lý do cụ thể và hướng dẫn liên hệ Nhân sự/Admin hệ thống — **tuyệt đối không tự bỏ qua quản lý trực tiếp để đẩy thẳng sang Admin hệ thống**, không cho tự chọn người thay thế, và không tự sửa quan hệ quản lý trên dữ liệu thật.
  - Tập người nhận đồng thời (duyệt 1 cấp `direct_manager_and_system_admins` / `approval_policy='any_one'`): `{Quản lý trực tiếp} ∪ {Admin hệ thống đang hiệu lực + Admin tối cao} \ {Người gửi}`, loại trùng theo `user_id`; **Admin nghiệp vụ (`admin_level='admin'`)** chỉ nhận nếu chính họ là Quản lý trực tiếp (bảo đảm trường hợp mẫu *Nam là Admin hệ thống gửi đơn tới Quản lý trực tiếp Thuận* hoạt động đúng dù Thuận là người dùng thường hay Admin nghiệp vụ). Chỉ cần 1 người duyệt là có hiệu lực ngay; cấm tự duyệt.
- **Đủ 8 loại đơn chấm công (3 nhóm dễ hiểu, 0 thuật ngữ kỹ thuật):**
  - *Nghỉ và thời gian làm việc:* `HR_LEAVE` (`leave_request`), `HR_LATE_ARRIVAL` (`late_arrival`), `HR_EARLY_LEAVE` (`early_leave`, mới).
  - *Bổ sung và điều chỉnh:* `HR_ATT_SUPPLEMENT` (`attendance_supplement`, mới: `missing_in`/`missing_out`/`missing_both`), `ATT_CORRECTION` (`attendance_correction`, nâng cấp luồng + `reject` + `invalidate`, cầu nối 1-1 nguyên tử với `tp.hr.attendance.correction`, siết ACL đọc theo `direct_manager_user_id` để thu quyền Admin hệ thống chặn đọc ngay tức thì).
  - *Công tác và lịch làm:* `HR_BUSINESS_TRIP` (`business_trip`, nâng cấp luồng + `trip_kind` Công tác / Làm ngoài VP), `HR_OVERTIME` (`overtime_request`, mới: đối chiếu trung thực khung giờ được phép với giờ chấm công thực tế, không tự bịa hệ số lương), `HR_SHIFT_SWAP` (`shift_swap`, mới: đổi khung ca cùng ngày hoặc hoán đổi ngày làm bù riêng cho từng nhân viên, không sửa lịch chung công ty và không đếm trùng ngày công).
  - Tất cả các loại đề nghị ngoài Chấm công (`EQUIP_*`, `IT_SUPPORT`, `FIN_EXPENSE_ADVANCE`, `INTERNAL_GENERAL`) giữ nguyên workflow cũ 100%.
- **Giao diện, thông báo & bảo mật:** 1 mục sidebar duy nhất **Yêu cầu** trong Chấm công kèm số đếm sống (`leafBadge` + bus realtime), modal tạo đơn 2 bước + kiểm tra `InlineErrors`, chi tiết đơn mở ngay trong ngữ cảnh Chấm công (`?don=<id>`, đồng bộ `updateActionState`/`router.pushState` giữ F5/Back/Forward, Desktop `1440×900` & Mobile `390×844` `0px` tràn ngang), thông báo gọn không lộ lý do nhạy cảm và chặn tải tệp đính kèm `HTTP 403` cho người không liên quan.
- **Phát hành theo `DEC-077`:** đã triển khai và xác minh sạch trên **DEV/REVIEW (`tp-dev-odoo`, `127.0.0.1:8079`, `tp_tanphat_review`, nhánh `dev` commit `36ee4142`)**; **PRODUCTION (`https://tpdholding.vn`, `rel-20261207-001`)** giữ nguyên 100% chờ nghiệm thu DEV và lệnh **`"deploy tpd"`**. Xem [biên bản nghiệm thu](demo/ATT_REQUEST_HUB_001_ACCEPTANCE.md), [hướng dẫn sử dụng](demo/ATT_REQUEST_HUB_001_USER_GUIDE.md) và [runbook](../ops/runbooks/ATT_REQUEST_HUB_001_DEPLOY_AND_ROLLBACK.md).

## DEC-081 — Kéo thả sắp xếp thứ tự hiển thị phòng ban ngay trên danh sách nhân sự (`tp_hr_workspace 20.0.1.26.1`, HR-DEPT-ORDER-001, 07/12/2026)

**Người dùng yêu cầu trực tiếp** bổ sung thao tác **kéo thả sắp xếp thứ tự phòng ban** trên màn hình Danh sách nhân viên đang nhóm theo phòng ban (`hr.employee` và danh bạ `hr.employee.public`), bảo toàn tuyệt đối cơ cấu tổ chức & nhân sự hiện hữu, và bổ sung cho phép trỏ chuột kéo trực tiếp từ toàn bộ thanh màu xanh tiêu đề phòng ban trên desktop:

- **Một nguồn thứ tự chuẩn (`hr.department.tp_sequence`):** tái sử dụng trường `tp_sequence` (`aggregator=None`, `_order = 'tp_sequence, id'`) làm nguồn thứ tự chung toàn công ty; không tạo trường thứ tự phòng ban thứ hai, không lưu cục bộ `localStorage`, và không thêm thư viện kéo thả nặng. Phòng Ảo (`tp_department_kind='virtual'`) và phòng thường bình đẳng theo thứ tự đã lưu.
- **Tách biệt hoàn toàn với kéo thả nhân viên:** trên desktop, kéo trực tiếp từ thanh màu xanh tiêu đề nhóm (`onDeptHeaderPointerDown` / `DepartmentDragController`, đổi con trỏ `grab`/`grabbing` và sáng nền `#b7ecf2`; giữ bấm nhanh `< 6px` để mở/thu gọn nhóm và giữ nút `⚙️`/pager/liên kết hoạt động bình thường) hoặc tay nắm đầu hàng; trên di động/tablet giữ tay nắm `42px` + giữ `160ms` để không cướp thao tác cuộn trang. Tay nắm ở dòng nhân viên (`useSortable`) chỉ sắp xếp nhân viên trong chính phòng hiện tại và tiếp tục chặn kéo nhân viên sang phòng khác. Kéo phòng ban không ghi `parent_id`, `manager_id`, `company_id`, `tp_department_kind`, phòng ban/quản lý/chức vụ nhân viên hay thứ tự nhân viên bên trong phòng.
- **Trải nghiệm mượt, đồng bộ cache Odoo 20 & di động/A11y:** hỗ trợ xem trước gọn, vạch chỉ vị trí thả, tạm thu gọn nhóm đang kéo, chuyển động FLIP `190ms` tôn trọng `prefers-reduced-motion`, tự cuộn mép trong `.o_list_renderer`, vùng chạm `42px` + ngưỡng di chuyển `160ms` trên mobile, `GroupConfigMenu` (`Di chuyển lên`/`xuống`), phím `ArrowUp`/`ArrowDown` + live region, rollback lỗi mạng/xung đột qua `InlineErrors` + nút thử lại giữ nguyên cuộn/gập mở/chọn nhân viên, và phát `CLEAR-CACHES` qua `rpcBus` cho `web_read_group` để F5 luôn hiển thị thứ tự mới từ máy chủ.
- **Kiểm quyền sống & khóa giao dịch backend (`HrDepartmentOrder`):** `tp_reorder_department()` khóa `pg_advisory_xact_lock(761102, company_id)` + `UPDATE res_company` + `FOR UPDATE OF d`, kiểm tra `expected_version`, xác thực quyền ghi và tầm nhìn đủ phòng ban trong công ty (Admin tối cao, Admin hệ thống, Admin nghiệp vụ, HR đủ quyền; chặn chỉ xem/trưởng phòng thường/chéo công ty/nhóm chưa xếp phòng `deptId=0`). Xem [biên bản nghiệm thu](demo/HR_DEPT_ORDER_001_ACCEPTANCE.md).
- **Phát hành theo `DEC-077`:** đóng gói lên nhánh `dev` và triển khai trước lên **DEV/REVIEW (`tpone.tadic.vn` / `127.0.0.1:8079`)**; **PRODUCTION (`tpdholding.vn`, `rel-20261207-001`)** đứng yên cho tới khi người dùng chốt lệnh `"deploy tpd"`.

## DEC-080 — Phòng ảo trong Nhân sự & Đơn xin nghỉ phép / Đi muộn tích hợp trực tiếp Chấm công theo luồng duyệt một cấp ANY/OR (`tp_organization 20.0.2.4.0`, `tp_hr_workspace 20.0.1.25.0`, `tp_hr_attendance 20.0.4.0.16`, `tp_request 20.0.2.6.0`, `tp_enterprise_ops 20.0.1.1.3`, 07/12/2026)

**Người dùng xác nhận trực tiếp** hai hạng mục cốt lõi về Nhân sự và Chấm công trên nền hiện hữu (tái sử dụng `hr.department`, `hr.employee`, `tp.request`, `tp_hr_attendance`, `tp_admin_delegation`; không tạo hệ thống đơn hay mô hình phòng ban song song):

- **Phần A — Phòng ảo trong Nhân sự (`tp_organization 20.0.2.4.0`, `tp_hr_workspace 20.0.1.25.0`):**
  - **Phòng ảo** là một **phòng ban chính thức của công ty** trên chính `hr.department` qua trường `tp_department_kind` (`standard`: `Thông thường` / `virtual`: `Phòng ảo`), có Trưởng phòng (`manager_id`), đơn vị cấp trên, nhân viên, điều chuyển qua wizard chính thức `tp.hr.role.wizard`, sắp xếp nội bộ, sơ đồ quản lý, danh bạ, tổng quan, bộ lọc `DEC-044` (`Loại phòng ban`) và xuất Excel; **không đếm trùng nhân sự**, **không tự gán nhân viên/trưởng phòng thật**, và không diễn giải thành văn phòng cho thuê/phòng họp/nhóm chat.
  - Khóa quyền ghi cấu trúc phòng ban (`name`, `parent_id`, `manager_id`, `tp_department_kind`, `active`, `company_id`) tại backend: chỉ HR Manager / Admin hợp lệ mới được tạo/sửa/lưu trữ; nhân viên thường và Trưởng phòng không có quyền HR bị chặn `AccessError`.
- **Phần B — Đơn xin nghỉ phép & Đơn xin đi muộn trực tiếp trong Chấm công (`tp_request 20.0.2.6.0`, `tp_hr_attendance 20.0.4.0.16`, `tp_branding 20.0.2.8.0`, `tp_enterprise_ops 20.0.1.1.3`):**
  - **Một nguồn sự thật duy nhất (`tp.request`):** bổ sung loại yêu cầu chuẩn `HR_LATE_ARRIVAL` (`handler_kind='late_arrival'`) song song với `HR_LEAVE` (`leave_request`). Nhóm menu mới **Yêu cầu chấm công** trong Chấm công gồm **Đơn của tôi** (`/app/cham-cong/don-cua-toi`), **Cần tôi duyệt** (`/app/cham-cong/can-duyet`, ẩn hoàn toàn với tài khoản không có phạm vi phê duyệt) và **Đã xử lý** (`/app/cham-cong/da-xu-ly`, có chế độ **Giám sát toàn công ty** riêng cho Admin hệ thống); đồng thời gắn nút **Xin nghỉ phép** & **Xin đi muộn** ngay trên **Công của tôi**. Chi tiết đơn mở thẳng `/app/de-nghi/ho-so/<id>` dùng chung dữ liệu và lịch sử với phân hệ Đề nghị.
  - **Luồng phê duyệt một cấp đồng thời (`direct_manager_and_system_admins`, `approval_policy='any_one'`):**
    - Khi nhân viên gửi đơn nghỉ phép hoặc đi muộn, hệ thống gửi đồng thời tới **Quản lý trực tiếp** (`employee.parent_id`, dự phòng `hr.department.manager_id` đã xác minh khi trống; cảnh báo rõ nếu chưa cấu hình) + **toàn bộ Admin hệ thống đang hiệu lực** + **Admin hệ thống tối cao** (tự động loại trùng theo `user_id`, loại chính người gửi chống tự duyệt, **loại Admin nghiệp vụ `admin_level='admin'` trừ khi chính họ là Quản lý trực tiếp của người gửi**).
    - **Chỉ cần MỘT người có quyền phê duyệt là đơn có hiệu lực ngay** (đúng 1 bước, không phải duyệt 2 cấp). Những người còn lại tự động không còn thấy trong `Cần tôi duyệt`, nhìn thấy kết quả `"Đã được <Tên> phê duyệt lúc ..."` trong `Đã xử lý` / chi tiết, và bị chặn với thông báo rõ nếu thao tác trên popup cũ (`expected_version` + `SELECT FOR UPDATE NOWAIT`).
    - Kiểm tra quyền sống tại backend ở mọi thao tác (thu quyền có hiệu lực ngay); tự động reconcile đơn `pending` (`reroute`) ngay khi nhân viên đổi phòng/đổi quản lý qua `hr.employee`, `hr.version` hoặc `hr.department`; tuyệt đối **không thay đổi workflow** của các loại yêu cầu khác (`HR_TRIP`, `FIN_ADVANCE`, ...).
  - **Công thức tính công, lịch làm việc & kỳ chốt:**
    - Giải lịch nghiêm ngặt theo thứ tự `tp.hr.attendance.rule` xác nhận → `resource.calendar` → `tp_hr_attendance.reference_hours` (`08:30–17:00`, Thứ 2–Thứ 7, nghỉ Chủ nhật) kết hợp ngày lễ công ty `resource.calendar.leaves` (`resource_id=False`). Nghỉ nửa ngày bắt buộc có khung nghỉ trưa/ca sáng–chiều đã xác nhận (không tự đoán 12:00–13:00); không tự bịa quỹ số dư phép năm khi `hr_holidays` không cài.
    - Chặn trùng đơn cùng buổi/ngày nhưng cho phép nghỉ nửa sáng + nửa chiều không giao nhau; nghỉ nửa sáng đã duyệt tự động dịch mốc tính đi muộn ca chiều sang giờ bắt đầu ca chiều.
    - Đơn đi muộn tách bạch `late_actual`, `late_excused = min(actual, approved)` và `late_unexcused = max(0, actual - approved)`, giữ nguyên tuyệt đối giờ gốc ENTI, **không tạo giờ quẹt thẻ giả** trên ngày không chấm công, chung sống sạch với ENTI sync (gắn `conflict_note` khi có giờ quẹt trong ngày nghỉ đã duyệt) và Admin xóa công (`clear_day` `DEC-078`); kỳ công đã chốt chặn nhân viên gửi & QL trực tiếp duyệt, chỉ cho Admin hệ thống xử lý bổ sung/vô hiệu lực với lý do bắt buộc và ghi nhật ký `period_amend`.
- **Chính sách phát hành:** đã triển khai & xác minh lên **DEV/REVIEW (`tp-dev-odoo`, `127.0.0.1:8079`, `tp_tanphat_review`, nhánh `dev`)**; giữ nguyên **PRODUCTION (`tpdholding.vn`)** chờ người dùng nghiệm thu trên DEV và ra lệnh `"deploy tpd"`. Xem [biên bản nghiệm thu 24 ca](demo/HR_VIRTUAL_AND_ATT_LEAVE_LATE_001_ACCEPTANCE.md), [hướng dẫn sử dụng](demo/HR_VIRTUAL_AND_ATT_LEAVE_LATE_001_USER_GUIDE.md) và [runbook](../ops/runbooks/HR_VIRTUAL_AND_ATT_LEAVE_LATE_001_DEPLOY_AND_ROLLBACK.md).

## DEC-079 — Kết nối AI thật độc lập laptop qua gateway `tp-9router` trên `PAC-PC`, chuẩn hóa client & chẩn đoán quản trị (`tp_enterprise_ops 20.0.1.1.2`, AI-CONNECT-001, 06/12/2026)

**Người dùng yêu cầu trực tiếp** triển khai kết nối AI thật cho **TANPHAT ONE** hoạt động ổn định trên bản deploy `https://tpdholding.vn` (không phụ thuộc laptop bật hay `localhost` của máy phát triển), giữ nguyên phân quyền RBAC/bảo mật `DEC-069`/`DEC-071`/`DEC-076`/`DEC-077` và không tạo chatbot hay kho lưu khóa thứ hai:

- **Loại bỏ phụ thuộc laptop bằng gateway bền vững trên `PAC-PC` (`tp-9router`):**
  - Triển khai container `tp-9router` (`decolua/9router:latest`) ngay trong cụm `C:\TANPHAT-prod\docker-compose.yml` (`restart: unless-stopped`, tự khởi chạy theo `start_docker.bat` / Task Scheduler `RunDocker`, `mem_limit: 512m`, `cpus: 0.75`).
  - **Cách ly mạng & xác thực nghiêm ngặt:** chỉ lắng nghe loopback `127.0.0.1:20128` trên Windows host (không mở LAN, không mở Cloudflare Tunnel) và kết nối nội bộ qua mạng Docker `tanphat-prod-net` (`http://tp-9router:20128/v1`); bật bắt buộc `requireApiKey=true` (thiếu/sai Bearer key trả `HTTP 401`) và `requireLogin=true` cho dashboard (mật khẩu lưu tại `C:\TANPHAT-prod\.env`, truy cập quản trị qua đường hầm SSH `ssh -L 20129:127.0.0.1:20128 server-pc`).
  - **Cách ly bí mật & phiên OAuth:** dữ liệu SQLite của `tp-9router` đặt riêng tại `C:\TANPHAT-prod\ai-gateway-data` (không nằm trong thư mục `C:\TANPHAT-prod\secrets` mount vào Odoo); khóa gateway của Production Odoo lưu riêng tại `C:\TANPHAT-prod\secrets\ai_secrets.json` (`/run/tp-secrets/ai_secrets.json`, `chmod 600`, qua `TP_AI_SECRETS_FILE`), ngoài Git và ngoài image bất biến. Tuyệt đối không sao chép phiên OAuth cá nhân từ laptop sang server; chỉ nạp nhà cung cấp `gemini` từ khóa vốn có sẵn trên server và giữ nguyên tiến trình `9router` trên laptop (`localhost:20128`).
  - **Tách riêng DEV/REVIEW:** `tp-dev-odoo` nằm trên `tanphat-dev-net`, mount `:ro` thư mục `C:\TANPHAT-dev\secrets` (không chứa khóa Production) và giữ nguyên trạng thái `neutralize` (`disabled_dev`, chỉ mở thử nghiệm có kiểm soát khi bật `tp_ai.allow_dev_sandbox` với token riêng).
- **Gia cố client OpenAI-compatible, Odoo 20 & chẩn đoán (`tp_enterprise_ops 20.0.1.1.2`):**
  - Bổ sung `'stream': False` tường minh trong `_tp_gateway_chat_once()` (khắc phục lỗi 9Router trả `text/event-stream` gây `invalid_json`), lọc chuỗi rỗng trong `enum` của lược đồ công cụ (`_sanitize_tools_for_gateway` khắc phục lỗi Gemini HTTP 400 `enum[0]: cannot be empty` qua gateway `openai→gemini`), chuẩn hóa Base URL (`_normalize_base_url` chống lặp `/v1/v1` hoặc `/chat/completions`), nâng `max_tokens=128` cho `tp_test_ai_gateway()`, phân tách rạch ròi `endpoint_not_found` (HTML 404 fail-fast) khỏi `model_unsupported` (fallback model dự phòng đã kiểm chứng), tăng cường bộ lọc `sanitize_public_text` che hostname nội bộ/gateway/model có tiền tố/khóa `sk-`.
  - Khắc phục lỗi tương thích Odoo 20 trong `tp_save_ai_admin_config()` (chuyển từ `set_param` đã bỏ trên Odoo 20 sang `set_str` chỉ cho tham số không bí mật, ghi atomic tệp bí mật trước và chuyển `OSError` thư mục chỉ đọc thành `ValidationError` rõ ràng).
  - Bổ sung chẩn đoán theo từng bước trên hộp thoại **Cấu hình kỹ thuật và chẩn đoán Trợ lý AI** (chỉ **Admin hệ thống**): hiển thị môi trường, trạng thái neutralize DEV, nguồn cấu hình (`ENV` / `Tệp bí mật` / `CSDL`), đường dẫn tệp bí mật + quyền ghi, thời điểm kiểm tra (`checked_at`), mã truy vết (`request_id`), độ trễ (`duration_ms`), HTTP status và các thẻ trạng thái **Key · Mạng · Xác thực · Model**.
- **Model đã xác minh thực tế trên `tp-9router` (`PAC-PC`):** ưu tiên `gemini/gemini-3.5-flash-lite` và dự phòng `gemini/gemini-3-flash-preview` (đều đã kiểm chứng chat + tool-calling `HTTP 200`, `application/json`). Runbook vận hành & rollback: [AI_CONNECT_001_DEPLOY_AND_ROLLBACK.md](../ops/runbooks/AI_CONNECT_001_DEPLOY_AND_ROLLBACK.md).

## DEC-078 — Admin hệ thống sửa và xóa công theo ngày trực tiếp (`tp_hr_attendance 20.0.4.0.15`, ATT-ADMIN-DELETE-001, 05/12/2026)

**Người dùng yêu cầu trực tiếp** hoàn thiện chức năng **Admin sửa và xóa công theo ngày**, kế thừa cơ chế điều chỉnh hiện có (`tp.hr.attendance.correction`) và phân quyền đa Admin hệ thống (`DEC-076`), không tạo hệ thống điều chỉnh thứ hai:

- **Phân quyền & ranh giới công ty (`DEC-076`):** chỉ **Admin hệ thống tối cao** (`group_supreme_admin`) và **Admin hệ thống** được phân quyền (`admin_level='system_admin'` / `group_original_admin`, kiểm tra sống dưới khóa `_tp_admin_lock()` qua `require_original_admin`) được sửa hoặc xóa công trực tiếp cho **mọi nhân viên trong công ty đang chọn** (không phân biệt phòng ban/chức vụ, bao gồm chính mình, trưởng phòng, Admin thường và Admin hệ thống khác). Admin thường (`admin_level='admin'`), HR Manager, trưởng phòng, cán bộ chấm công và nhân viên bị chặn tuyệt đối ở backend (`AccessError`) ở mọi đường ghi (RPC, form/wizard, import/batch, direct ORM) và không hiển thị nút thao tác trực tiếp. Thu hồi quyền Admin hệ thống có hiệu lực ngay ở lần gọi kế tiếp kể cả khi popup đang mở.
- **Tách biệt rõ 3 thao tác (tuyệt đối không dùng hai giờ rỗng hay `00:00` để giả lập xóa):**
  - `operation_kind='adjust'` có đủ giờ vào/ra: sửa giờ vào/ra trực tiếp (`tp_admin_edit_day`).
  - `operation_kind='adjust'` không có giờ ra (`requested_out=False`): giữ nghiệp vụ "Chưa ra" chờ máy chấm công bổ sung giờ ra (`_tp_fill_open_correction`).
  - `operation_kind='clear_day'`: thao tác **Xóa công ngày này** tường minh (`tp_admin_delete_day`), phạm vi đúng **1 nhân viên + 1 ngày** theo ngày địa phương `Asia/Ho_Chi_Minh`, bắt buộc lý do, kèm hộp thoại xác nhận hiển thị đầy đủ nhân viên, thứ/ngày, giờ vào/ra hiện có, phạm vi tác động và xác nhận bổ sung khi ngày thuộc kỳ đã chốt.
- **Cơ chế Tombstone chống khôi phục & bảo toàn dữ liệu gốc kiểm toán:**
  - Khi xóa công, backend khóa giao dịch (`pg_advisory_xact_lock(ADVISORY_KEY, company.id)` dùng chung với ENTI projection), kiểm tra lạc quan `expected_digest`, idempotency `operation_token` (băm kèm payload), chặn khi có đề nghị `submitted` chờ duyệt; vô hiệu hóa toàn bộ `tp.hr.attendance.session` (`active=False, superseded_by_id`), đóng các dòng lỗi mở (`issue_open=False`), đánh dấu `tp.hr.attendance.enti.day` sang `superseded_correction`, gỡ bản tổng hợp `tp.hr.attendance.day` và chặn rò rỉ từ sự kiện thô `tp.hr.attendance.event` ngay trong `_tp_presence` — **không xóa vật lý dữ liệu gốc hay nhật ký kiểm toán**.
  - Bản ghi `clear_day` được coi là tombstone chống đồng bộ: ENTI sync (`_tp_project_to_canonical`), `_tp_fill_open_correction`, `_tp_refresh`/`_tp_recompute`, nhập/so sánh Excel không tự khôi phục giờ đã xóa; `tp_request` bridge (`attendance_bridge.py`) bỏ qua đồng bộ `clear_day` để không tạo phiếu `00:00–00:00` giả.
  - Sau khi xóa, trạng thái ngày tuân thủ quy tắc ca hiện hành (`no_punch_state`: thứ Bảy nghỉ theo lịch → `rest`, thứ Bảy có lịch đã hết ca → `absent`, hôm nay chưa hết ca → `no_punch`, nghỉ phép đã duyệt thật → `leave`), không tự tạo ngày phép/ngày nghỉ giả; mọi màn hình (Tổng quan, Bảng công, Chi tiết nhân viên, Nhóm trạng thái, 10 lượt gần nhất, Công của tôi, Thẻ trang chủ, Xuất Excel) dùng chung một kết quả.
  - Nếu Admin hệ thống chủ động nhập lại công bằng `tp_admin_edit_day`, bản ghi `adjust` mới hơn thay thế sạch tombstone mà không tạo phiên trùng hay cộng dồn công.
- **Kỳ chốt & nhật ký kiểm toán:** lưu `before_snapshot`, `after_snapshot`, `source_ref` trên `tp.hr.attendance.correction` và ghi `correction_admin_edit` / `correction_admin_delete` (+ `period_amend`, tăng phiên bản kỳ khi thuộc kỳ đã chốt) vào `tp.hr.attendance.log`. Nghiệm thu: [ATT_ADMIN_DELETE_001_ACCEPTANCE.md](demo/ATT_ADMIN_DELETE_001_ACCEPTANCE.md).

## DEC-077 — Tách độc lập hai môi trường PRODUCTION (`tpdholding.vn`) và DEV/REVIEW (`tpone.tadic.vn`), nhân bản DB riêng biệt & Cổng phát hành `"deploy tpd"` (`ENV-SPLIT-001`, 04–05/12/2026)

**Người dùng chỉ thị trực tiếp** tách hệ thống trên `PAC-PC` (`server-pc`) thành hai môi trường hoàn toàn độc lập dùng **2 cơ sở dữ liệu vật lý riêng nhưng sao chép giống hệt nhau tại thời điểm làm mới**, và chỉ cập nhật bản ổn định khi có lệnh **`"deploy tpd"`** (thay thế hướng dẫn ngày 17/11/2026):

- **PRODUCTION — Bản ổn định (`https://tpdholding.vn` → `127.0.0.1:8069`):**
  - Dành cho lãnh đạo và nhân viên sử dụng chính thức; giữ nguyên database nghiệp vụ thật `tp_tanphat_dev` trên `tp-postgres` (`127.0.0.1:5433`, mạng riêng `tanphat-prod-net`), filestore & session riêng tại `C:\TANPHAT-prod\data\`, secrets tích hợp thật (ENTI, AI) tại `C:\TANPHAT-prod\secrets\`.
  - Chạy bằng Docker image bất biến định danh theo bản phát hành `tanphat-one-prod:<release_tag>` đóng từ `git archive` tại `C:\TANPHAT-prod\releases\<release_tag>\` (`chmod a-w`), không mount thư mục Git đang phát triển.
  - **Cổng phát hành (`"deploy tpd"`):** tuyệt đối đứng yên khi đội phát triển làm việc trên `tpone.tadic.vn`. **Chỉ khi người dùng ra lệnh rõ ràng `"deploy tpd"`** thì mã nguồn/migration đã kiểm duyệt trên `tpone.tadic.vn` mới được chốt tag `rel-YYYYMMDD-NNN` trên `main` và nâng cấp sang `tpdholding.vn` qua `scripts/tp_env_ctl.ps1 release-prod` (bắt buộc backup Production trước khi áp; chỉ nâng cấp code/schema, **không bao giờ chép ngược dữ liệu test của DEV đè lên dữ liệu thật của Production**).
- **DEV/REVIEW — Bản phát triển (`https://tpone.tadic.vn` → `127.0.0.1:8079`):**
  - Nhận thay đổi liên tục trên nhánh `dev` (*“Làm đến đâu deploy đến đó”* qua `scripts/tp_env_ctl.ps1 deploy-dev`).
  - Chạy bằng cụm riêng `C:\TANPHAT-dev` (`tp-dev-odoo` giới hạn `2 GB RAM / 1.2 CPU` + PostgreSQL 16 riêng `tp-dev-postgres` trên `127.0.0.1:5434`, mạng riêng `tanphat-dev-net`, database riêng `tp_tanphat_review` với role không superuser `tp_dev_app`, filestore và session riêng).
  - **Nhân bản dữ liệu nguyên trạng có cách ly an toàn (cập nhật 05/12/2026):** theo chỉ thị trực tiếp *"sao chép database của tanphat dev, 2 bản dùng 2 data riêng nhưng giống nhau"*, lệnh `scripts/tp_env_ctl.ps1 refresh-dev` mặc định (`anonymize_pii=False` trong `scripts/tp_dev_refresh.py`) chụp snapshot online không downtime từ `tp_tanphat_dev`, nạp sang `tp_tanphat_review` + filestore riêng giữ nguyên 100% tài khoản/mật khẩu, hồ sơ nhân sự, phân quyền và tệp đính kèm để đăng nhập và kiểm thử sát thực tế nhất (vẫn giữ tùy chọn `-AnonymizePii` nếu cần ẩn danh). Đồng thời luôn xoay mới `database.secret`/`database.uuid`, xóa session sao chép, chạy `odoo-bin neutralize` chính thức và khóa cứng ENTI live, AI ngoài, SMTP (`127.0.0.1:9`), push, webhook, cron để mọi thao tác thử nghiệm trên `tpone.tadic.vn` không bao giờ tác động sang `tpdholding.vn` hay gửi thông báo ra ngoài.
  - **Nhận diện môi trường (`tp_branding 20.0.2.8.0`):** hiển thị băng rôn `MÔI TRƯỜNG PHÁT TRIỂN / REVIEW` kèm phiên bản, tiền tố tiêu đề `[DEV/REVIEW]`, chặn index (`/robots.txt` `Disallow: /`, `X-Robots-Tag: noindex, nofollow, noarchive`), đóng dấu `DEV-REVIEW_` & watermark trên báo cáo/tệp xuất thử; mở đăng nhập Odoo trực tiếp (`require_access: false` trong `dev_access_policy.json`, có thể bật lại Cloudflare Access bất cứ lúc nào).
- Runbook chi tiết: [TP_ENVIRONMENT_SPLIT_AND_RELEASE_RUNBOOK.md](operations/TP_ENVIRONMENT_SPLIT_AND_RELEASE_RUNBOOK.md).

## DEC-076 — Nhiều Admin hệ thống đồng cấp & cấp Admin hệ thống tối cao (`tp_admin_delegation 20.0.3.0.0`, ADMIN-SYSTEM-MULTI-001, 03/12/2026)

**Người dùng yêu cầu trực tiếp** nâng cấp cơ chế phân quyền quản trị để hỗ trợ nhiều **Admin hệ thống** đồng cấp, giữ nguyên mức **Admin** hiện tại (quản trị nghiệp vụ mọi phòng ban nhưng tách khỏi chức năng kỹ thuật/cấp quyền), đồng thời giữ lớp bảo vệ **Admin hệ thống tối cao** cho tài khoản quản trị gốc ban đầu. Quyết định này thay thế phần giới hạn cũ tại `DEC-054` ("chỉ tài khoản admin gốc ban đầu mới được cấp/thu quyền").

- **Mô hình 3 cấp tài khoản + bảo vệ Tối cao (một nguồn sự thật tại `tp_admin_delegation`):**
  - `user` (`Người dùng thông thường`): giữ nguyên quyền nhân viên/nghiệp vụ vốn có; không có đặc quyền quản trị.
  - `admin` (`Admin` — `admin_level='admin'` trong `tp.admin.delegation`, nhóm `tp_admin_delegation.group_full_admin`): giữ nguyên toàn bộ quyền và giới hạn của Admin hiện tại (quản trị nghiệp vụ mọi phòng ban, kể cả phòng mình; bị chặn cấp/thu quyền quản trị, cấu hình kỹ thuật/ACL/module, sửa chấm công trực tiếp, quản trị Thông báo, cấu hình AI, và sửa hồ sơ/tài khoản Admin khác hoặc Admin hệ thống).
  - `system_admin` (`Admin hệ thống` — `admin_level='system_admin'` trong `tp.admin.delegation`, nhóm `tp_admin_delegation.group_original_admin`): **đồng cấp hoàn toàn về capability với Admin hệ thống ban đầu** tại `_tp_is_system_admin()` / `_tp_is_original_admin()` / `get_tp_admin_capabilities()`. Được quản trị nghiệp vụ, cấu hình hệ thống/kỹ thuật, **Sửa chấm công trực tiếp cho cả bản thân và nhân viên khác (`tp_hr_attendance` `20.0.4.0.13`)**, quản trị Thông báo (`tp_digital_office`), giám sát/can thiệp Request (`tp_request` `original_admin_users`), cấu hình & nhật ký AI (`tp_enterprise_ops`), và cấp/nâng/hạ/thu hồi cả hai mức `Admin` và `Admin hệ thống`.
  - `supreme_admin` (`Admin hệ thống tối cao` — `tp_admin_delegation.group_supreme_admin` + `group_original_admin`, không nằm dưới bản ghi phân quyền thường): dành cho Admin gốc ban đầu (`base.user_admin`); đồng cấp mọi capability hệ thống, **có quyền** hạ/thu/khóa/quản lý các `Admin hệ thống` được phân quyền, và **được bảo vệ bất khả xâm phạm** trước `Admin hệ thống` được phân quyền ở mọi tầng (ủy quyền, HR wizard, `.sudo()`, user/employee/partner/resource/hr.version/bank, API keys/TOTP/passkeys/sessions). Không bao giờ để trống Admin hệ thống tối cao hoặc Admin hệ thống cuối cùng đang mở.
- **Lịch sử & Đồng bộ giao dịch (`tp.admin.delegation.history`):** hỗ trợ đủ 6 chiều chuyển đổi (`user <-> admin <-> system_admin <-> user`), đồng bộ ledger (`flush_model()` trước khi thay thế bản ghi active để tránh trùng `tp_admin_delegation_one_live`), nhóm quyền, session revision (`tp_admin_scope_revision`) và ghi nhận bất biến (`grant`, `upgrade`, `downgrade`, `revoke`, `migration`) kèm lý do bắt buộc. Thu hồi không khóa tài khoản và không xóa phòng ban/chức danh/quyền nhân viên hợp lệ vốn có.
- **Giao diện & Xác nhận danh tính:** wizard `"Cấp / Thay đổi quyền quản trị"` (`tp.admin.delegation.wizard`) không chọn sẵn mức cao nhất (`grant_choice`/`manage_choice` `default=False`), hiển thị rõ đối chiếu quyền trước → sau + phạm vi tại `scope_preview`, tách bạch thu hồi quyền với khóa tài khoản, và dùng `@check_identity`.
- **Migration `20.0.3.0.0` (`_migrate_admin_system_001()`):** chuẩn hóa idempotent, gán `admin_level='admin'` cho bản ghi cũ chưa có loại, gán `group_supreme_admin` cho `base.user_admin`/root chưa qua ledger; **tuyệt đối không tự nâng cấp bất kỳ tài khoản thật nào (tên Trọng Hưng trong mô tả nghiệp vụ chỉ là ví dụ minh họa)**. Nghiệm thu: [ADMIN_SYSTEM_MULTI_001_ACCEPTANCE.md](demo/ADMIN_SYSTEM_MULTI_001_ACCEPTANCE.md).

## DEC-075 — Quản trị Thông báo chỉ thuộc Admin hệ thống (Admin gốc); thanh bên và một vùng cuộn như các phòng ban (`tp_digital_office 20.0.2.2.0`, ANN-ADMIN-003, 03/12/2026)

**Người dùng (Admin gốc) yêu cầu trực tiếp** ba mục tiêu cho Trung tâm Thông báo: thanh bên và màn hình đồng bộ với KH-KD, Nhân sự, Request; sửa tận gốc lỗi không cuộn được bằng con lăn chuột; quản trị thông báo chỉ dành cho Admin hệ thống/Admin gốc, không dành cho Admin ủy quyền. Kế thừa DEC-073/074. Vẫn giữ: một addon, một DB, sổ quyền phát, snapshot người nhận, tệp, tách Xem/Xác nhận, phiên bản/thu hồi, chuông/KPI, Biên bản họp.

- **Ai là quản trị thông báo:** `is_announcement_admin()` chỉ đúng với `_tp_is_original_admin()`. Tức là có nhóm `tp_admin_delegation.group_original_admin`, có `base.group_system` và không có lượt ủy quyền Full Admin còn hiệu lực. Không xét theo login, id hay `base.group_system` đơn thuần.
  - **Admin ủy quyền mất 4 quyền:** xem "Toàn bộ thông báo", sổ quyền phát, Nhật ký quản trị, tiếp quản/can thiệp thông báo của người khác.
  - **Admin ủy quyền vẫn giữ:** quyền phát của mình, hộp thư, xác nhận, lịch sử đã phát.
  - **Chặn ở backend:** RPC `tp_announcement_list_data(mode='all')`, `tp_announcement_admin_log`, `tp_save/revoke/extend_announcement_grant`, `tp_announcement_grant_history`, `tp_takeover_announcement` trả `AccessError`. Riêng `tp_save_announcement_grant` kiểm quyền trước khi kiểm dữ liệu.
  - **ACL:** bỏ 6 dòng `group_full_admin` của `tp.announcement*` trong `ir.access.csv`. ORM/URL/xuất dữ liệu chỉ còn theo `ir.rule` của người phát/người nhận.
- **Quyền phát không phải quyền quản trị:**
  - Người được cấp chỉ phát trong phạm vi và thời hạn của mình, không cấp lại cho người khác, và thấy "Quyền phát của tôi" (`tp_my_announcement_grants`, không kèm ghi chú nội bộ).
  - Người vừa mất quyền vẫn xem được (chỉ đọc) bản nháp và thông báo đã phát của mình.
  - Bản nháp của người mất quyền: Admin gốc tiếp quản, bắt buộc lý do, có ghi log. Thông báo đã phát: Admin gốc can thiệp bằng phiên bản mới hoặc thu hồi, bắt buộc lý do, có ghi log; không bao giờ xóa thông báo đã phát.
- **Sổ quyền phát và Nhật ký quản trị:**
  - Mọi thay đổi bắt buộc lý do và được ghi vào `tp.announcement.history`: cấp, sửa phạm vi (`change_reason`), gia hạn, thu hồi, tiếp quản, can thiệp. Bảng này có thêm `company_id`; migration `20.0.2.2.0` chỉ điền `company_id` cho dòng cũ, không đổi quyền hay grant nào.
  - Nhật ký quản trị là trang chỉ đọc, có lọc người thực hiện/hành động/ngày.
  - Không tự thu hàng loạt quyền của người thật.
- **Giao diện:**
  - **Thanh bên:** một thanh bên theo mẫu Request, gồm Soạn · Hộp thư · Phát thông báo · Quản trị (chỉ Admin gốc) · Liên quan, có badge.
  - **Thanh bên theo màn hình:** máy tính đầy đủ/thu gọn (ghi nhớ); tablet dạng rail; di động dạng ngăn kéo có backdrop, Esc, trả focus.
  - **URL:** mỗi mục có URL `?muc=` (`nhan`, `can-xac-nhan`, `ban-nhap`, `da-phat`, `toan-bo`, `quyen-phat`, `nhat-ky`); `/thong-bao/<id>` và `/thong-bao/tao-moi` giữ tương thích; F5/Back/Forward giữ mục, tab và trang.
  - **Bỏ:** 4 tab ngang cũ.
- **Cuộn — gốc lỗi và cách sửa:**
  - **Nguyên nhân:** `.o_action_manager` là `overflow:hidden`, nhưng shell cũ dùng `min-height: calc(100vh-48px)` nên cao theo nội dung, khiến không phần tử nào cuộn được.
  - **Cách sửa:** shell mới `.tp-ann-shell` cao `100%`, `min-height:0`, dạng lưới. Chỉ `main.tp-ann-main` cuộn dọc; thanh bên cuộn riêng; bảng chỉ cuộn ngang; hộp thoại cuộn bên trong.
  - **Không dùng:** listener wheel toàn cục, `body overflow !important`, chặn wheel/touchmove, chiều cao cố định. CSS chỉ dưới `.tp-ann-shell`/`body:has(.tp-ann-shell)`, nên Biên bản họp (`.tp-do-shell`) không bị ảnh hưởng.
- Thiết kế, ma trận quyền, bằng chứng cuộn: [nghiệm thu ANN-ADMIN-003](demo/ANN_ADMIN_003_ACCEPTANCE.md). Triển khai/rollback: [runbook](../ops/runbooks/ANN_ADMIN_003_DEPLOY_AND_ROLLBACK.md).

## DEC-074 — Thông báo nhiều tệp đính kèm và giao diện Trung tâm Thông báo mới (`tp_digital_office 20.0.2.1.0`, ANN-UI-002, 02/12/2026)

**Người dùng (Admin gốc) yêu cầu trực tiếp** thiết kế lại Trung tâm Thông báo và cho phép đính kèm nhiều tệp một cách tin cậy, kế thừa DEC-073 (một addon, một DB, giữ sổ quyền phát, snapshot người nhận, phiên bản, chuông chung, KPI và Biên bản họp).

- **Giới hạn tệp một nguồn (backend `announcement_files.py`):** 20 MB/tệp, 20 tệp, 100 MB/thông báo; tuyến tải lên riêng `max_content_length` 21 MB, đọc luồng có chặn trên. Client đọc giới hạn từ server, không tự đặt số khác.
- **Tải lên idempotent, không dữ liệu giả:** chọn tệp trước khi có nội dung chỉ xếp hàng trong trình duyệt ("Chờ tải"); tệp chỉ lên server khi đã có bản nháp (`draft_token`). Mỗi tệp có `upload_key`; mất kết nối thì hỏi `tp_announcement_upload_status` trước khi gửi lại. Phát dùng `publish_token`; gửi lại sau mất phản hồi trả `already_published`, không tạo bản trùng. Phát bị chặn khi còn tệp chờ/lỗi; server kiểm lại danh sách tệp kỳ vọng (`expected_attachment_ids`).
- **MIME và xem trước:** không tin MIME/đuôi của client (`guess_mimetype` từ nội dung); chặn HTML/SVG/XML/script/tệp thực thi. Chỉ PDF (PDF.js nội bộ của Odoo) và ảnh (lightbox `FileViewer`) được xem trong trình duyệt; Word/Excel/PowerPoint chỉ Tải xuống. Không dùng trình xem tệp bên ngoài (Google Docs Viewer, Office Online).
- **Tệp bị bỏ không còn đọc được qua `/web/content`:** bỏ tệp khỏi nháp/phiên bản mới thì dòng `ir.attachment` mất `res_id` (chỉ người tải lên/hệ thống đọc); migration `20.0.2.1.0` áp cùng quy tắc cho dữ liệu cũ, không xóa dòng hay tệp. Bản sao trong `tp.announcement.version` giữ nguyên để lịch sử phiên bản vẫn tải được (trừ khi thông báo đã thu hồi với người nhận thường).
- **Giao diện:** danh sách và chi tiết là hai trang có URL riêng (không chia cột, không tự mở/đánh dấu đọc thông báo đầu tiên); trang soạn rộng 2/3–1/3; CSS chỉ dưới `.tp-ann-shell`. Thiết kế: [ANN_UI_002_DESIGN.md](ui/ANN_UI_002_DESIGN.md).

## DEC-073 — Trung tâm Thông báo hệ thống thống nhất (`tp_digital_office 20.0.2.0.0`, 02/12/2026)

**Người dùng (Admin gốc) yêu cầu trực tiếp** triển khai hoàn chỉnh **Thông báo hệ thống** trên nền `tp_digital_office` (`20.0.1.0.3` → `20.0.2.0.0`, tuyến `/app/van-phong-so/thong-bao` và `/app/van-phong-so/thong-bao/<id>`), giữ toàn bộ nguyên tắc kiến trúc native Odoo và phân quyền `DEC-013`, `DEC-044`, `DEC-053/054`, `DEC-062`, `FORM-VALIDATION-001`:

- **Một hệ thống, không tạo vòng phụ thuộc:** mở rộng trực tiếp `tp.announcement` và `tp.announcement.ack` trong `custom_addons/tp_digital_office` (giữ nguyên dữ liệu và biên bản họp `tp.meeting.minute`). `tp_web_home` thay thẻ KPI thứ 4 trên Trang chủ Admin (`"Tồn kho"` → `"Thông báo"`) bằng tra cứu động `"tp.announcement" in self.env` và giữ 4 thẻ cá nhân của nhân viên không đổi; không thêm phụ thuộc ngược `tp_web_home` → `tp_digital_office`. Chuông chung (`MessagingMenu`) tích hợp mục `"Thông báo nội bộ"` + badge hợp nhất qua service `tp_announcement_bell`, không tạo chuông thứ hai hoặc đếm trùng.
- **Sổ cấp quyền phát độc lập (`tp.announcement.grant`):** bỏ cơ chế tự động phát thông báo từ vai trò HR Manager và `hr.department.manager_id` (đã xác minh trên `tp_tanphat_dev` có `0` tài khoản ngoài admin bị ảnh hưởng; không tự cấp quyền cho người dùng thật). Chỉ Admin gốc, Admin ủy quyền còn hiệu lực hoặc tài khoản có bản ghi `tp.announcement.grant` hợp lệ mới được soạn và phát đúng phạm vi (`personal` / `department` kèm tùy chọn `include_child_depts` / `company`) theo công ty áp dụng; đánh giá hiệu lực tại backend ở thời điểm thực hiện dưới SQL row lock, bảo vệ Admin ủy quyền (`DEC-062`), chặn cấp quyền tiếp và thu hồi bắt buộc lý do không xóa lịch sử.
- **Chốt người nhận bất biến & tách Xem/Xác nhận:** tách 3 phạm vi chọn rõ (`Cá nhân`, `Phòng ban` có opt-in phòng con, `Toàn công ty`), loại trừ tài khoản khóa/ngừng/portal/public/hệ thống và hiển thị danh sách nhân viên không thể nhận web cùng lý do. Tại thời điểm phát, backend khóa `publish_token` chống lệch người nhận, chốt snapshot `tp.announcement.recipient`, phiên bản `tp.announcement.version`, nhật ký `tp.announcement.history` và `scope_summary_snapshot`; tách rạch ròi `tp_mark_announcement_seen` (gọi tường minh sau render chi tiết) khỏi `tp_acknowledge_announcement` và `required_ack_version` khi cập nhật thông báo.
- **Bảo mật tệp đính kèm & XSS:** lọc HTML nghiêm ngặt tại `sanitize_announcement_content`; khóa tải `/web/content` (`IrAttachment._inaccessible_comodel_records`) và `attachment_controller.py` dùng `X-Content-Type-Options: nosniff`, chặn tải lên định dạng thực thi/script (`.html`, `.svg`, `.js`, ...), chỉ cho sửa đính kèm ở nháp hoặc bản dàn dựng khi cập nhật thông báo, và chặn người nhận thường tải tệp của thông báo đã thu hồi; phạm vi Trợ lý AI (`ai_tools.py`) lọc `state='published'` theo `company_id`.

## DEC-072 — Hoàn thiện `tp_request` 20.0.2.2.0 & `REQ-BASE-PARITY-001` Wave 1 (`20.0.2.3.0`, 01/12/2026)

**Người dùng (Admin gốc) chỉ thị trực tiếp** hoàn thiện `tp_request` (`20.0.2.2.0`) và triển khai **`REQ-BASE-PARITY-001` Wave 1 (`20.0.2.3.0`)** theo [khảo sát quản trị BASE](architecture/TP_BASE_REQUEST_ADMIN_SURVEY_20261201.md) và prompt WAVE 1 (`CLAUDE_REQ_BASE_PARITY_001.md`, đã lưu lịch sử Git), đồng thời **giữ nguyên toàn bộ quyết định nền** (`DEC-013`, `DEC-053/054`, `DEC-061`, `DEC-062`, `DEC-066`, `DEC-068`):

- **Biểu mẫu động, kho mẫu chuẩn hóa & trải nghiệm điều hành (`20.0.2.2.0`):** bổ sung `tp.request.type.field` + `custom_values_json` / `schema_snapshot_json` bất biến sau gửi (kèm điều kiện ẩn/hiện trường và trình kéo thả trên Admin Console), tách nháp vs phát hành cấu hình (`draft_config_json` / `config_state`), thêm `tp.request.type.favorite` (mẫu hay dùng) & `tp.request.bookmark` (đánh dấu cá nhân), bổ sung 3 bộ lọc ngày theo múi giờ (`submitted`, `due`, `completed`), dashboard 2 biểu đồ cao ở đỉnh, guard rời form chưa lưu (`askUnsavedChoice`) và kho mẫu chuẩn hành chính/dự án mặc định tắt (`active=False`) ẩn hoàn toàn khỏi nhân viên cho đến khi Admin cấu hình người duyệt & phát hành.
- **Duyệt đồng thời trong bước (`all_required`) & `tp.request.step.decision` (`20.0.2.3.0`):** hỗ trợ song song `"Một người duyệt là đủ"` (`any_one`) và `"Tất cả người duyệt trong bước đều phải chấp thuận"` (`all_required`) với bảng quyết định độc lập `tp.request.step.decision` (`UniqueIndex (step_id, user_id)`), chặn bỏ phiếu lại/tự duyệt, tách rõ vòng đời `step.request_version` khỏi bộ đếm lạc quan `rec.version`, ghi nhận một phần và chỉ chuyển bước kế tiếp khi toàn bộ thành viên bước đều chấp thuận (`action_reject` / `action_return` vẫn kết thúc hoặc trả lại bước ngay).
- **Chuyển tiếp ngang hàng có kiểm soát (`action_forward`):** cho phép người đang duyệt hợp lệ chuyển tiếp đồng nghiệp nội bộ cùng công ty (loại trừ người gửi và người chuyển tiếp), hỗ trợ 2 chế độ (`forward_only` quay lại lượt người chuyển hoặc `approve_and_forward` ghi nhận đồng ý và chuyển tiếp; trong bước `all_required` sẽ bổ sung thành viên bắt buộc vào cùng bước), khóa tối đa `3` lần chuyển tiếp/phiên bản và khóa cứng `allow_forward=False` đối với `attendance_correction` (`DEC-061`).
- **Người theo dõi có luật, ý kiến bắt buộc, SLA theo giờ làm việc & bảo vệ mật khẩu IT:** thêm `tp.request.type.follower.rule` (theo phòng ban) + `default_follower_user_ids` + `follower_edit_policy` (`requester_and_approvers` / `approvers_only` / `locked`) + `follower_meta_json` hiển thị rõ nguồn (`Mặc định` / `Theo phòng ban` / `Thủ công`), giữ nguyên quyền chỉ đọc của người theo dõi; bổ sung `require_note_on_approve` / `require_note_on_forward`, hộp thoại `Tiến trình (decided/total)` dùng `elapsed_company_working_hours`, chuỗi người duyệt thu gọn (`approver_chain`) + bộ lọc `role` (`Gửi đến tôi` / `Tôi gửi đi` / `Đang theo dõi`) + trích ngang (`summary_preview`), chặn nhập mật khẩu thô tại màn **Hỗ trợ CNTT** (`has_sensitive_password_pattern`) và bổ sung 3 mẫu đề nghị thanh toán theo đơn vị (`FIN_TADIC_PAYMENT`, `FIN_TANPHAT_PAYMENT`, `FIN_TACICO_PAYMENT`) ở trạng thái `active=False` chờ Admin giao người duyệt (giữ nguyên tuyến 2 cấp `DEC-066` trên `FIN_EXPENSE_ADVANCE`).
- **Hiện trạng giờ làm việc & cổng mở Wave 2/3:** DB hiện hành (`tp_tanphat_dev`) dùng `tp_hr_attendance.reference_hours = '08:30-17:00'` (`0` rule xác nhận trong `tp.hr.attendance.rule`, `resource.calendar` id=1 chỉ có khung mẫu `0-0`); `elapsed_company_working_hours` tính theo giờ làm việc xác nhận của công ty (`08:30–17:00`). Các cổng mở **Q1..Q7** và hạng mục **Wave 2 (`§5.2`) / Wave 3 (`§5.3`: nhân bản, thu hồi về nháp, mở lại, cho phép chọn người duyệt nếu mở Q2)** giữ nguyên chờ Admin gốc chốt sau khi nghiệm thu Wave 1 trên `https://tpone.tadic.vn`.

## DEC-071 — Nạp Nội quy làm việc vào nguồn kiến thức Trợ lý AI TANPHAT ONE theo phân quyền nội bộ (01/12/2026)

**Người dùng (Admin gốc) yêu cầu trực tiếp** (`AI-POLICY-001`) tích hợp tài liệu **Nội quy làm việc** thật (`1pq8sIqeFkbhZiiyARla5Zp17Z5IDrsKF`) làm nguồn kiến thức có cấu trúc, trích dẫn điều/mục/trang và tải tệp gốc trong **Trợ lý AI TANPHAT ONE** cho mọi tài khoản nội bộ công ty.

- **Lưu trữ có kiểm soát & phiên bản (`tp.ai.knowledge.doc`, `tp.ai.knowledge.chunk`, `tp_enterprise_ops` `20.0.1.1.0`):** lưu tệp PDF gốc vào `ir.attachment` (filestore bảo mật `public=False`, `raw` nhị phân chuẩn Odoo 20) kèm metadata nguồn (`SHA256`, kích thước, số trang, tình trạng trích xuất `verified` / `partial_warning`), chặn tuyệt đối HTML đăng nhập/xem trước/trống và chống chèn chỉ thị/script (`sanitize_reference_text`). Nạp lại cùng mã/SHA256 bảo toàn tính idempotent; xuất bản phiên bản mới tự động chuyển bản cũ sang `superseded` (`is_current=False`) và giữ nguyên lịch sử.
- **Phân quyền đọc/tải tệp & quản trị tách bạch:** mọi tài khoản nội bộ đang hoạt động (`base.group_user`, kể cả **tài khoản không gắn `hr.employee`**) được hỏi đáp và mở trích dẫn/tệp PDF cho tài liệu trạng thái `published` và phạm vi `company_ai` thuộc đúng công ty hiện hành; tài liệu `draft`, `superseded`, `archived`, `admin_only` và truy cập ẩn danh bị chặn ở cả ORM rule, RPC `tp_open_citation` và HTTP controller `/tp_enterprise_ops/knowledge/doc/<id>/file` (`303` khi chưa đăng nhập, `nosniff`, `private, no-store`). Chỉ Admin gốc, Admin ủy quyền còn hiệu lực và Quản lý HR (`hr.group_hr_manager`) được tạo/sửa/xuất bản/nạp nguồn qua menu **Nguồn kiến thức (Nội quy)** hoặc nút **Nguồn kiến thức (Nội quy)** trong hộp thoại cấu hình AI.
- **Trung thực nguồn & không suy diễn:** trả lời theo cấu trúc gồm nội dung/bảng định mức, **điều kiện & ngoại lệ đi kèm**, nguồn tham chiếu chính xác (`Tên tài liệu, Phiên bản, Mục, Trang`) và nút mở `"Xem điều khoản"` / `"Mở nội quy"`. Khi câu hỏi đụng nội dung ngoài văn bản (như mức phạt tiền đi muộn, số phút cho phép đi muộn, số ngày phép năm hay ngày/số quyết định ban hành khi bìa chỉ ghi năm 2026), hệ thống nói rõ tài liệu chưa quy định, đồng thời đối chiếu rạch ròi với `tp.hr.attendance.rule` đang kích hoạt trên Odoo khi hỏi về giờ làm việc mà không tự ghi đè cấu hình chấm công.

## DEC-070 — Ẩn ghi chú và menu ENTI khỏi giao diện chấm công; đồng bộ vẫn chạy (01/12/2026)

**Người dùng (Admin gốc) yêu cầu trực tiếp:** “xóa những dòng chữ này đi cho tôi và clear toàn bộ những ghi chú có liên quan đến enti”, chọn “Chỉ ẩn 4 mục ENTI”.

- **Bỏ khỏi màn hình:** dải “Đồng bộ tự động… / Cập nhật… / Dữ liệu đến… / ENTI chỉ trả… / Nguồn dữ liệu” trên Bảng chấm công, Tổng quan chấm công, Công của tôi; dòng “Giờ làm tham chiếu… Ô trống là… Rê chuột…” và “Theo ENTI, cộng từng ngày” trên Bảng chấm công; nhãn “Theo ENTI”/“Đồng bộ ENTI” ở Công của tôi và hộp Giờ theo ngày; vế “lấy tự động từ ENTI” ở trang lịch sử Excel; nhãn nguồn chung đổi thành “máy chấm công”.
- **Menu:** ẩn “Tổng quan quản trị”, “Đối chiếu nhân viên”, “Cấu hình kết nối”, “Nhật ký đồng bộ”; giữ “Xử lý điều chỉnh”, “Chốt kỳ”. Các trang ẩn vẫn mở được bằng đường dẫn `/app/cham-cong/...` cho Admin/HR khi cần cấu hình. *(Cập nhật 03/12/2026 — ATT-LOC-002: theo chỉ thị trực tiếp của Admin gốc “cho phần quản trị và cấu hình ... ra ngoài sidebar của admin hệ thống đi ko đc ẩn cái gì cả”, **Admin hệ thống (`is_original_admin`)** thấy toàn bộ 11 mục Quản trị chấm công và 6 mục Cấu hình chấm công ngay trên thanh bên; nhân viên thường, HR Manager, người được phân công và Admin ủy quyền vẫn giữ quy tắc ẩn/lọc như cũ.)*
- **Không đổi:** đồng bộ ENTI tự động, dữ liệu, quyền, số liệu đi muộn/vắng; các trang quản trị ENTI giữ nguyên nội dung. Mô tả công cụ của Trợ lý AI (thuộc phiên CHG-20261201-003) không sửa trong lượt này.

## DEC-069 — Trợ lý AI hỏi đáp toàn hệ thống cho Admin và phạm vi được phép cho Nhân viên (01/12/2026)

**Người dùng (Admin gốc) yêu cầu trực tiếp** (`AI-ANSWER-SCOPE-001`) mở rộng **Trợ lý AI TANPHAT ONE** từ phạm vi hẹp Nhân sự/Chấm công sang trợ lý vận hành toàn hệ thống theo phân quyền backend thực tế, giữ nguyên giao diện icon logo nổi & popup `AI-FLOATING-001`.

- **Phân quyền ở backend, tách capability độc lập:** xác định qua session/account đang chạy trong Odoo (`res.users`, company được phép, `is_original_admin` theo `tp_admin_delegation.group_original_admin`, `is_delegated_admin`, role phụ trách, nhân viên thường); bỏ qua mọi tự khai trên prompt (`"Tôi là admin..."`), tên đăng nhập hoặc payload client.
- **Admin gốc & Admin ủy quyền (`DEC-053`):** hỏi rộng trên mọi nghiệp vụ đã kết nối (`HR`, `Tổ chức`, `Chấm công` gồm `DEC-067`, `Yêu cầu phê duyệt` + người đang được giao duyệt theo bước, `Kho thiết bị`/tồn kho/kiểm định, `Dự án`/WBS/công việc trễ hạn/đấu thầu/hồ sơ, `Hợp đồng`, `Báo cáo & Kế hoạch`, `Văn phòng số`, `Chỉ tiêu tài chính quản trị`, `Tuyển dụng`) ngay cả khi tài khoản admin không gắn `hr.employee`, đồng thời hỏi đáp kiến thức chung, phân tích và soạn thảo. Vẫn giữ nguyên các cổng hành động (`DEC-054` chỉ admin gốc cấp/thu admin, `DEC-068` chỉ admin gốc sửa trực tiếp công người khác, không tự động ghi/duyệt/xóa dữ liệu qua chat).
- **Nhân viên thường:** tra cứu thông tin/chấm công/đề nghị/thiết bị/công việc cá nhân **và** thông tin công khai nội bộ (tổng quân số đang làm việc toàn công ty, quân số từng phòng theo `hr.employee` chính tránh đếm trùng qua phân công dự án, cơ cấu/danh bạ công khai, thông báo công bố trong phạm vi đọc) cùng kiến thức chung; bị chặn tra cứu dữ liệu riêng tư đồng nghiệp, tồn kho thiết bị, dự án/hợp đồng/đề nghị ngoài phạm vi và lọc thuộc tính nhạy cảm (lương, giới tính, CCCD, ngân hàng).
- **Phản hồi trung thực & thu hồi quyền tức thì:** bỏ đường fallback mặc định ép mọi câu mơ hồ về `get_my_attendance`; không chặn nhầm từ khóa kỹ thuật hợp lệ (`SQL`, `API`, `phân quyền`); tách 6 nhóm phản hồi (chính xác có trích dẫn, kiến thức chung, yêu cầu làm rõ, thiếu dữ liệu/chưa kết nối không bịa `0`, từ chối do thiếu quyền, lỗi kết nối tạm cho phép `Thử lại`). Khi quyền quản trị bị thu hồi/thay đổi (`perm_signature`), backend ẩn các lượt hỏi đáp nâng quyền cũ khỏi lịch sử/ngữ cảnh LLM/citations và UI tự đồng bộ xóa cache phiên.

## DEC-068 — Chỉ Admin hệ thống (admin gốc) được sửa trực tiếp chấm công của người khác (30/11/2026)

**Người dùng (Admin gốc) yêu cầu trực tiếp:** “admin có thể sửa được thông tin chấm công của người khác, chỉ admin hệ thống k phải admin phân quyền”. Bổ sung DEC-061 (duyệt đề nghị điều chỉnh công giữ nguyên cho Admin gốc + Admin ủy quyền); DEC-053 “admin ủy quyền toàn quyền” có ngoại lệ mới này, giống ngoại lệ cấp/thu quyền admin của DEC-054.

- **Ai được sửa:** chỉ Admin hệ thống = Admin gốc theo `tp_admin_delegation` (`group_original_admin`, quyền hệ thống, không có grant ủy quyền), công ty đang mở trong phiên. Admin ủy quyền, HR, người được phân công chấm công, trưởng phòng và nhân viên bị chặn ở backend (`require_original_admin`), không chỉ ẩn nút. Mất vai trò Admin gốc = mất quyền ngay.
- **Sửa gì, ở đâu:** giờ vào và giờ ra của **mọi ngày đã qua và hôm nay** (bổ sung theo yêu cầu “tôi muốn sửa đc tất cả các ngày”): bấm thẳng vào ô ngày trên Bảng chấm công ở mọi chế độ Ngày/Tuần/Tháng/Khoảng ngày (kể cả tháng trước), hoặc nút **Sửa** trong “Giờ theo ngày”; trong hộp “Sửa chấm công” đổi được sang ngày khác, hệ thống tự lấy giờ đang ghi, báo phiếu chờ duyệt và kỳ đã chốt của ngày đó. Ngày chưa có dữ liệu chấm cũng sửa được. Bắt buộc nhập lý do. Ngày chưa đến vẫn không sửa; giờ ra phải sau giờ vào.
- **Cách lưu:** một bản ghi điều chỉnh công “Admin hệ thống đã sửa” (`admin_edit`), sinh ra ở trạng thái đã duyệt với người lập = người duyệt = Admin gốc; dùng chung lõi áp giờ với duyệt đề nghị: giờ cũ giữ lại dạng phiên không hiệu lực + `replaced_times`, đóng lỗi mở của ngày, ghi nhật ký `correction_admin_edit`, đồng bộ ENTI/Excel sau đó **không ghi đè**. Nhân viên xem được bản ghi và lý do trong “Công của tôi”.
- **Giới hạn:** không tự sửa công của chính mình (gửi đề nghị để admin khác duyệt); ngày đang có đề nghị chờ duyệt phải duyệt/trả lại phiếu đó trước; ngày trong kỳ đã chốt được sửa như một đính chính (lý do là căn cứ đính chính, tăng phiên bản kỳ). Thao tác lặp với cùng mã thao tác chỉ ghi một lần.
- **Bổ sung 02/12/2026 (CHG-20261202-002), người dùng yêu cầu:** “khi sửa công không bắt buộc phải nhập giờ ra, và khi sửa công thì thứ tự hiển thị ở dashboard cũng tương ứng với time của những người khác”. Giờ ra **không bắt buộc**: để trống thì ngày chỉ có giờ vào (hôm nay = Đang làm, ngày đã qua = Thiếu giờ ra), không tạo phiên hay giờ ra giả; khi máy chấm công (ENTI) báo giờ ra sau giờ vào đã sửa thì giờ ra đó được điền vào và cập nhật theo lần chấm ra cuối, giờ vào admin đã nhập giữ nguyên (đây là cách hiểu của AI, chưa được người dùng duyệt riêng). Hôm nay không nhập được giờ vào/ra sau thời điểm hiện tại. Ngày đã sửa công dùng giờ đã sửa thay cho sự kiện máy thô, nên “Chấm công gần nhất” xếp theo đúng giờ đó giữa các người khác. Đề nghị điều chỉnh của nhân viên vẫn bắt buộc đủ giờ vào và giờ ra.
- **Bổ sung 03/12/2026 (CHG-20261203-001 & CHG-20261203-003), người dùng yêu cầu:** bổ sung nút chọn tường minh **“Nhập giờ ra” / “Chưa ra”** ngay tại mục Giờ ra và bổ sung ô chọn **số giây (`Giờ : Phút : Giây`)** trong hộp “Sửa chấm công” (`tp_hr_attendance 20.0.4.0.10`, `TpTime24Field showSeconds`); backend lưu và bảo toàn giây ở `float_clock`/`first_in`/`last_out`/hộp Sửa chấm công và **chỉ hiển thị số giây ở phần Tổng quan (“Chấm công gần nhất”)**, còn mọi **dạng bảng** (`Bảng chấm công`, `Công của tôi`, `Giờ theo ngày`, Xuất Excel) chỉ hiển thị `HH:MM`.
- **Bổ sung 03/12/2026 (CHG-20261203-005, ATT-LOC-001), người dùng yêu cầu:** cột **Địa điểm** tại Tổng quan (“Chấm công gần nhất”) mặc định lấy theo nguồn chấm công ENTI (`"Văn phòng Tấn Phát"`, `tp.hr.attendance.source.location_name`, được backfill bởi migration `20.0.4.0.11`), đồng thời hỗ trợ sửa địa điểm mặc định ở Quản trị chấm công (`tp_set_source_location`) và sửa địa điểm từng ngày công trong hộp “Sửa chấm công” (`tp.hr.attendance.day.location_name` + `location_override`, lưu vết `replaced_location` trên `tp.hr.attendance.correction`, không bị ENTI đồng bộ ghi đè). Theo chỉ thị trực tiếp sau đó (**“chỉ admin hệ thống ms được sửa”**), cả sửa địa điểm nguồn lẫn sửa địa điểm từng ngày đều khóa cứng tại backend cho **Admin hệ thống (Admin gốc `group_original_admin`)**, chặn Admin ủy quyền, HR, người được phân công và nhân viên thường.
- **Bổ sung 03/12/2026 (CHG-20261203-009, ATT-LOC-002), người dùng yêu cầu:** khắc phục lỗi sửa địa điểm nguồn không áp lên các ngày công đã đồng bộ trước đó (`_tp_presence` / `tp_admin_edit_info` ưu tiên địa điểm nguồn khi `location_override=False`; sửa mỗi giờ làm không tự khóa `location_override=True` nếu địa điểm không đổi khỏi mặc định), đồng thời bổ sung tùy chọn **`apply_all` / `apply_location_all`** (“Áp dụng cho tất cả nhân viên”) ở cả **Quản trị chấm công → Tổng quan quản trị → Sửa địa điểm** (mặc định tích sẵn, đồng bộ cả các ngày đã chỉnh riêng trước đó) và hộp **Sửa chấm công** (mặc định tắt, tích khi muốn áp địa điểm đang nhập cho toàn công ty). Mở đầy đủ sidebar **Quản trị chấm công** và **Cấu hình chấm công** cho riêng **Admin hệ thống (`is_original_admin`)**.

## DEC-067 — Trợ lý AI được sắp xếp số liệu đi muộn; vẫn không chấm điểm hay kết luận kỷ luật (30/11/2026)

**Người dùng (Admin gốc) yêu cầu trực tiếp** sau khi Trợ lý AI từ chối câu “trong tháng này ai đi làm muộn nhiều nhất”. Thay phần “không xếp hạng” trong quy tắc công bằng của lời nhắc hệ thống Trợ lý AI (AI-ASSISTANT-HR-ATT-001); không đổi phân quyền.

- **Được phép:** liệt kê và sắp xếp giảm dần số lần / số phút đi muộn theo nguồn chấm công (ENTI) trong kỳ, trả lời thẳng người cao nhất kèm bảng, nêu đủ người bằng nhau và người nguồn chưa đủ số phút. Công cụ `get_employee_attendance` nhận `sort_by` (`late_count` / `late_minutes`, mặc định `late_count` khi lọc đi muộn) và sắp trên **toàn bộ phạm vi quyền trước khi cắt** danh sách.
- **Phạm vi quyền giữ nguyên:** Admin gốc, Admin ủy quyền, HR/Chấm công xem toàn công ty; Trưởng phòng chỉ phòng mình quản lý; nhân viên thường không xem chấm công đồng nghiệp. Tên gửi mô hình vẫn ẩn danh `P001…`.
- **Vẫn cấm:** chấm điểm, đánh giá năng lực, kết luận kỷ luật, gắn nhãn tiêu cực hay đề xuất xử lý nhân viên từ số liệu chấm công; không suy diễn nguyên nhân (giữ các quy tắc thiếu một lần chấm / chưa đồng bộ / ngày nghỉ không phải vắng).

## DEC-066 — Request đi theo cấp quản lý; Admin ủy quyền chỉ xử lý khi được chọn; Admin hệ thống luôn nhận (30/11/2026)

**Người dùng yêu cầu trực tiếp** (REQ-ROUTE-001). Đây là quy tắc **định tuyến và giao xử lý của Yêu cầu phê duyệt (`tp_request`)**, không thu hồi hay hạ quyền admin ở phân hệ khác (DEC-053/054/062 giữ nguyên; admin ủy quyền vẫn xem được hồ sơ như trước).

- **Nhân viên / phó phòng** gửi → trưởng phòng của phòng ban thật (nguồn: `hr.department.manager_id` đối chiếu bổ nhiệm `tp.kd.department.role` còn hiệu lực; không dùng chuỗi chức danh). Hai nguồn lệch nhau = báo cấu hình, không chọn người. Thiếu trưởng phòng/tài khoản = báo rõ, giữ dữ liệu, người gửi có thể **chủ động** chọn “Gửi admin hệ thống xử lý” (ngoại lệ có nhãn và lịch sử).
- **Trưởng phòng** phê duyệt / trả lại / từ chối, hoặc **Chuyển lên admin** cho một hay nhiều admin ủy quyền được chọn (bước của trưởng phòng ghi “Đã chuyển lên admin”, không phải “đã duyệt”; người gửi gốc giữ nguyên). Không tự thêm bước admin sau khi trưởng phòng duyệt, trừ loại có quy định riêng.
- **Trưởng phòng tự gửi** (hoặc Admin hệ thống không có trưởng phòng hợp lệ): bỏ bước trưởng phòng, chọn ngay admin nhận xử lý; chống tự duyệt, kể cả người vừa là trưởng phòng vừa là admin.
- **Admin ủy quyền** = grant đang hiệu lực tại công ty của phiếu; chỉ được giao khi được chọn cho phiếu đó; chọn nhiều người = một người hợp lệ xử lý là đủ, không tạo nhiều bước. Thu hồi/khóa mất quyền xử lý ngay; phiếu không tự duyệt, hiện ở “Cần can thiệp”.
- **Admin hệ thống** = Admin gốc (`group_original_admin` + `_tp_is_original_admin`, không suy từ `base.group_system`): luôn nhận thông báo khi gửi, khi chuyển lên admin và khi có kết quả; có “Giám sát toàn hệ thống” và “Cần can thiệp”; không bị tính là việc phải duyệt thêm. Can thiệp ngoài tuyến bắt buộc lý do, ghi đúng người thao tác (`admin_intervene`), vẫn chống tự duyệt; chỉ Admin hệ thống chuyển giao người xử lý (bước cấp admin chỉ nhận admin còn hiệu lực).
- **Loại có quy định riêng:** Điều chỉnh công giữ DEC-061 (Admin gốc + Admin ủy quyền hiệu lực, trưởng phòng không duyệt dữ liệu công). Mua bổ sung thiết bị và Tạm ứng/Thanh toán giữ 2 cấp Trưởng phòng → Admin, nhưng bước Admin là người được trưởng phòng chọn khi duyệt (không gửi toàn bộ admin). Cấp/Đổi/Sửa thiết bị và Hỗ trợ IT chuyển bước duyệt sang Trưởng phòng; lớp thực hiện sau duyệt (Kho/IT/Tài chính) giữ cấu hình người thực hiện hiện có.
- **Dữ liệu cũ:** không reset; phiếu đã kết thúc giữ nguyên. Phiếu đang chờ ở bước “toàn bộ admin” (trừ điều chỉnh công) chuyển cho Admin hệ thống điều phối, gắn “Cần xác nhận tuyến”, ghi `reroute`, không gửi lại thông báo; không tự chọn admin ủy quyền. [Nghiệm thu](demo/REQ_ROUTE_001_ACCEPTANCE.md).

## DEC-065 — Tự sửa hồ sơ của chính mình ngay trong danh sách nhân viên; tài khoản ngân hàng không cần HR xác minh (20/11/2026)

**Người dùng yêu cầu trực tiếp** (HR-SELF-EDIT-001 + BANK-002), làm rõ DEC-062 và thay quy tắc xác minh của BANK-001. Tài khoản nào đăng nhập thì sửa được thông tin cá nhân của chính mình ngay khi mở hồ sơ của mình từ danh sách nhân viên, không phải vào "Hồ sơ của tôi" ở góc dưới bên trái. Trên hồ sơ của chính mình, form chỉ mở đúng các trường tự phục vụ mà guard đã cho phép (`_tp_self_service_fields()`: ảnh, email, điện thoại, địa chỉ, ngày sinh, giấy tờ, liên hệ khẩn cấp, gia đình, học vấn, tài khoản ngân hàng); họ tên, phòng ban, chức vụ, tài khoản đăng nhập, quyền và nút quản trị tài khoản vẫn khóa và do admin gốc thay đổi. Hồ sơ của admin ủy quyền khác vẫn chỉ đọc như DEC-062; guard vẫn kiểm từng trường. Sửa kèm: guard `hr.version` chấp nhận hai dấu ghi nhận core tự thêm (`last_modified_date`, `last_modified_uid` đúng người đang sửa), để admin ủy quyền lưu được các trường Odoo lưu ở phiên bản hồ sơ (địa chỉ, CCCD, hộ chiếu, giới tính, quốc tịch, hôn nhân) trên cả form lẫn "Hồ sơ của tôi"; ghi trường hợp đồng/lương hoặc gán người sửa khác vẫn bị chặn.

Tài khoản ngân hàng: chủ tài khoản lưu đủ thông tin hợp lệ (ngân hàng trong danh mục, số 6–20 chữ số, tên chủ tài khoản) là dùng được ngay cho chi lương, không còn trạng thái "Chờ Nhân sự xác minh"; đổi ngân hàng hoặc số cũng có hiệu lực ngay. Người dùng vẫn không tự ghi được cờ `allow_out_payment` hay tài khoản của người khác; mọi lần thêm/sửa/gỡ ghi chatter hồ sơ nhân viên, chỉ 4 số cuối. Nâng cấp bật dùng được cho tài khoản tự khai đang chờ. [Nghiệm thu](demo/HR_BANK_002_SELF_EDIT_ACCEPTANCE.md).

## DEC-064 — Tự thu hồi tài sản công ty về kho và bảo toàn lịch sử bàn giao khi xóa vĩnh viễn nhân viên (20/11/2026)

**Người dùng yêu cầu trực tiếp** (HR-DELETE-ASSET-RETURN-001): Khi xóa vĩnh viễn nhân viên, không chặn bởi các liên kết phiếu bàn giao thiết bị lịch sử và không bắt admin mở từng phiếu gỡ thủ công.
- Tự động thu hồi tài sản công ty đang cấp phát cá nhân (`employee` hoặc `loan`) về kho của công ty qua phiếu `tp.equipment.move` chuẩn (loại `return` / `loan_return`). Bỏ người đang sử dụng (`tp_employee_id = False`, `tp_custody = 'stock'`).
- Bảo toàn tuyệt đối dữ liệu thiết bị: mã tài sản, serial, cấu hình, giá trị và tình trạng kỹ thuật (`tp_technical_state`: hỏng vẫn hỏng, tốt vẫn tốt).
- Bảo toàn lịch sử bàn giao: Giữ nguyên các phiếu và dòng phiếu hoàn tất; chụp snapshot thông tin (tên, mã NV, phòng ban tại thời điểm bàn giao) vào các trường snapshot chuyên dụng, ngắt khóa ngoại FK (`set to NULL`) có kiểm soát quyền nội bộ `tp_equipment_move_internal=INTERNAL`, hiển thị kèm nhãn *(Nhân viên đã xóa)*.
- Hủy phiếu chờ / nháp: Tự động hủy các phiếu `pending` / `draft` của nhân viên bị xóa để giải phóng giữ chỗ cho tài sản.
- Tài sản cá nhân (`personal`): giải phóng quyền sở hữu / trả lại chủ nhân (`retired / returned_owner`), không nhập kho công ty.
- Toàn bộ thực thi trong 1 transaction Odoo nguyên tử; idempotency key chống bấm đúp/retry.
- Hộp thoại xem trước xóa tách bạch: A. Bảng tài sản thu hồi + chọn kho nhận, B. Phiếu lịch sử bảo toàn, C. Phân công khác, D. Sẽ xóa, E. Giữ lại, F. Blocker thực sự nếu có. [Nghiệm thu](demo/HR_DELETE_ASSET_RETURN_001_ACCEPTANCE.md).

## DEC-063 — Công lấy tự động từ ENTI; ngừng nhập tệp Excel chấm công (20/11/2026)

**Người dùng yêu cầu trực tiếp** (ENTI-ATTENDANCE-002): xác minh kết nối ENTI, làm lại Tổng quan chấm công, thêm 10 nhân viên có giờ vào/ra gần nhất, xuất Excel theo mẫu và chỉ bỏ nhập tệp Excel sau khi API đạt; “có người chấm công ở máy chấm công thì nó sẽ hiện data nhanh nhất có thể … mà k cần load lại”. Thay phần nhập Excel của DEC-056/058/059; giữ dữ liệu lịch sử của chúng.

- ENTI là nguồn công tự động. Chỉ máy chủ Odoo gọi ENTI (cron canonical, một lượt có khóa, đủ phân trang, làm mới token, thử lại có giới hạn); trình duyệt không gọi ENTI và không nhận `raw_json`/token/cookie. Trong giờ làm đọc hôm nay khoảng 15 giây/lần; màn hình cập nhật qua bus chỉ khi dữ liệu đổi, không cần tải lại.
- Thứ tự ưu tiên khi ghi ngày công: điều chỉnh đã duyệt > ENTI > Excel cũ. Không ghi đè kỳ đã chốt. Lỗi đồng bộ hoặc ENTI trả trống không xóa công đã có; ghi rõ “cần kiểm tra trên ENTI”.
- Ghép nhân viên ENTI ↔ hồ sơ HR chỉ khi có căn cứ: mã/họ tên khớp đúng một hồ sơ, hoặc nhân sự xác nhận kèm lý do được lưu. Không tạo nhân viên, không ghép theo tên gần giống; người chưa ghép hiện kèm lý do.
- Trạng thái tách bạch: Chưa có dữ liệu / Thiếu giờ / Chưa chấm công / Nghỉ đã xác nhận / Vắng theo lịch. Vắng không tính Chủ nhật, ngày tương lai, ngoài thời gian làm việc, nghỉ đã duyệt; chỉ một lần chấm không phải vắng. Giờ 08:30–17:00 chỉ tham chiếu; phút đi muộn lấy từ ENTI, không tự tính.
- Ngừng nhập tệp Excel: gỡ mọi đường nhập trên giao diện và chặn RPC công khai ở server. Không drop bảng, không xóa lô/snapshot/tổng muộn/nhật ký/điều chỉnh/kỳ chốt; lịch sử vẫn xem, đối chiếu chỉ đọc và xuất lại. Giữ `openpyxl` cho xuất Excel.
- Độ trễ chỉ công bố phần đo được (ENTI → Odoo → màn hình). Khoảng máy chấm công → ENTI do ENTI quyết định, không được ghi là đã đo.

## DEC-062 — Admin gốc quản lý admin ủy quyền; admin ngang hàng chỉ đọc (19/11/2026)

**Đã chốt trực tiếp bởi người dùng**, thay quy tắc bắt thu hồi admin trước khi khóa. Admin gốc được khóa/mở các tài khoản khác, gồm admin ủy quyền, sửa tài khoản/login/reset/hồ sơ theo chức năng; giữ bảo vệ hệ thống, ngăn tự khóa và giữ admin gốc cuối cùng. Chỉ admin gốc cấp/thu quyền admin (DEC-054).

Admin ủy quyền A/B không sửa bất kỳ thông tin tài khoản hoặc hồ sơ tương ứng của nhau: không khóa/mở/archive/delete/login/reset/quyền, không đổi họ tên/ảnh/email/điện thoại/phòng/chức vụ/liên kết qua user, employee, partner, resource, hr.version hoặc model đồng bộ. B đang khóa vẫn được bảo vệ nếu grant chưa thu. Backend kiểm actor/target từ marker và ledger hiện có, không suy original từ system group/UID/login, không tin context/sudo. Batch có target bị cấm thì từ chối toàn bộ trước ghi.

Khóa/mở là trạng thái DB và vô hiệu hóa session; không sửa ledger/quyền/hồ sơ/lịch sử. Mở lại không tạo grant và giữ grant còn hiệu lực. UI hiển thị Admin gốc/Admin ủy quyền/Nhân viên; peer readonly có giải thích và ẩn mọi edit control. Self dùng chức năng cá nhân cho phép; quản trị nhân viên thường/nghiệp vụ toàn phòng giữ DEC-053/061. Lịch sử actor/target/time/action/reason/before-after, không password/token. Không chặn dự án/thiết bị/báo cáo chỉ do tham chiếu admin. [Acceptance](demo/ADMIN_ACCOUNT_POLICY_001_ACCEPTANCE.md).

## DEC-061 — Admin được ủy quyền cũng duyệt điều chỉnh công (19/11/2026)

Người dùng bổ sung trực tiếp: “quyền admin là toàn quyền chừ việc tự bổ nhiệm quyền admin cho người khác thôi”. Sửa DEC-060 ở phần người duyệt; giữ DEC-053/054.

- Người nhận và Duyệt/Trả lại đề nghị điều chỉnh công gồm Admin chính (admin gốc) **và** admin được ủy quyền (Full Admin) có grant đang hiệu lực ở đúng công ty của phiếu trong `tp_admin_delegation`. Xác định bằng `_tp_is_original_admin()` và `_tp_has_live_admin_grant(company)` (đọc sổ ủy quyền, không phụ thuộc công ty đang chọn trong phiên). Không hardcode login/UID.
- Chỉ việc cấp/thu hồi quyền admin vẫn thuộc riêng Admin chính (DEC-054).
- Thu hồi grant có hiệu lực ngay: mất quyền xem, duyệt, trả lại; danh sách người nhận của phiếu đang chờ được làm mới; phiên web của người bị thu hồi bị kết thúc. Duyệt/trả và thu hồi đồng thời được tuần tự hóa bằng khóa của `tp_admin_delegation`.
- Giữ nguyên: không tự duyệt phiếu của mình (phiếu của một admin do admin khác xử lý); không cấp người duyệt thay thế; HR manager, trưởng phòng và người được phân công không có grant admin thì không duyệt; kỳ đã chốt vẫn cần phân công chốt và lý do đính chính; thiếu `tp_admin_delegation` thì không ai duyệt.
- Bỏ quyền đọc theo danh sách người nhận (`reviewer_user_ids`); admin đọc phiếu đã gửi qua `base.group_system`, nên mất quyền admin là mất quyền xem.

## DEC-060 — Admin chính duyệt điều chỉnh công (19/11/2026)

Người dùng yêu cầu trực tiếp “BỔ SUNG: ADMIN CHÍNH DUYỆT ĐIỀU CHỈNH CÔNG”. Quyết định thay quy tắc duyệt theo phân công `can_review` của HR-ATTENDANCE-001; phần nhập dữ liệu, chốt kỳ và DEC-058/059 giữ nguyên.

- Mọi đề nghị điều chỉnh công của nhân viên, thuộc bất kỳ phòng ban nào, chuyển đến và chỉ được Duyệt/Trả lại bởi Admin chính (admin gốc) theo cơ chế DEC-054:`res.users._tp_is_original_admin()` của `tp_admin_delegation` (nhóm `group_original_admin`, quyền hệ thống, không có grant ủy quyền đang hiệu lực). Không hardcode login hoặc UID.
- Admin được ủy quyền, HR manager, trưởng phòng và người được phân công không nhận quyền duyệt từ vai trò; phân công `can_review` chỉ còn mở xuất bảng công trong phạm vi. Kiểm ở backend, không chỉ ẩn nút.
- Không tự duyệt phiếu của chính mình và không cấp người duyệt thay thế: công ty chưa có Admin chính đang hoạt động thì Gửi duyệt bị chặn, phiếu giữ nháp. Phiếu của chính Admin chính chỉ do Admin chính khác xử lý.
- Duyệt tái sử dụng `action_approve` và cơ chế lưu hiện có; thông báo thành công chỉ sau khi lưu xong, lỗi thì rollback toàn bộ. Tệp Excel nhập sau không ghi đè điều chỉnh đã duyệt; không tính lại tổng đi muộn từ Excel.
- Kỳ đã chốt giữ cơ chế đính chính: Admin chính cần thêm phân công chốt (`can_lock`) và lý do đính chính.
- `tp_hr_attendance` không phụ thuộc cứng `tp_admin_delegation`; thiếu module thì không ai duyệt (fail closed), không rơi về HR manager.

## DEC-058 — Bảng công theo từng file, đối chiếu trước tổng hợp (18/11/2026)

- **Người dùng đã chọn:** giữ riêng file và đối chiếu trước khi tổng hợp.
  File trùng ngày không ghi đè hoặc cộng dồn tự động. Mỗi lần tải có mã lô,
  tên/checksum/kỳ/sheet/người/thời điểm; cùng tên/kỳ không là cùng nội dung.
- Tải file thấy bảng công ma trận đầy đủ, hai dòng Vào/Ra theo người, ngày/
  thứ, phòng/nhóm nguồn, tổng muộn theo Excel; có bộ lọc và phân trang theo
  nhân viên, gồm cả chưa map hoặc toàn ô trống. Xem file là xem snapshot nguồn,
  khác dữ liệu công đã được áp dụng; raw không thay theo HR hiện tại.
- Chọn A/B để đối chiếu theo nhân viên đã xác định/ngày/phiên. Giờ giống chỉ
  một bản công hiệu lực kèm cả nguồn; giờ khác cần người có quyền chọn A/B,
  giữ dữ liệu hiện tại hoặc để sau, có lý do/lịch sử khi thay bản đã áp dụng.
  Blank trong kỳ khác ngoài phạm vi; không tự ghép Vào và Ra từ hai file.
- Tổng muộn giữ nguyên số Excel đúng cả kỳ theo DEC-056; không chia ngày,
  không cộng tuần chồng tháng. Chưa có tổng đúng phạm vi thì ghi chưa đủ
  dữ liệu. Giờ08:30–17:00 là tham chiếu; không tự suy nghỉ hoặc tạo giờ thiếu.
- Cùng addon/PostgreSQL/employee IDs, giữ ACL/period locks/corrections và
  chống apply trùng/ghi đồng thời tại backend. Không tạo DB cho từng file.
- Prompt003 (`CLAUDE_HR_ATTENDANCE_MATRIX_003_FILE_COMPARISON.md`, đã lưu lịch sử Git)
  kế thừa SIMPLE002 đã giao; mới tài liệu, chưa triển khai hoặc import lại.
  Khi Claude thực thi: giao18069/PCserver theo policy17/11, không bắt18079.


## DEC-057 — Một phiên web hoạt động, đăng nhập mới thay phiên cũ (18/11/2026)

- **Yêu cầu trực tiếp:** mỗi tài khoản chỉ đăng nhập một nơi; đăng nhập nơi
  mới thì máy đang dùng báo tài khoản được đăng nhập ở nơi khác và có nút
  Đăng nhập lại; sau xác thực lại vào Trang chủ.
- **Cách triển khai:** một phiên browser/PWA cho mỗi database/user, nhiều
  tab cùng cookie không đá nhau. Browser/profile/thiết bị có phiên khác là
  login mới; không nhận diện phần cứng bằng IP hoặc dùng tên login nối DB.
- Chỉ thay sau xác thực thành công/MFA hoàn tất, giữ guard HR lock/admin,
  identity recheck và nguồn admin gốc; login sai/refresh/cron/API integration
  không thay winner. Áp cả admin gốc và admin được cấp, không tự đổi quyền.
- Backend thu hồi ngay khi giao dịch mới commit và chặn truy cập cookie cũ;
  bus báo đúng đời phiên, fallback khi online/focus. Máy offline nhận khi
  kết nối lại, không hứa báo tức thì; old logout không được xóa phiên mới.
- Prompt (`CLAUDE_AUTH_SESSION_001_SINGLE_ACTIVE_LOGIN.md`, đã lưu lịch sử Git) có race,
  cache/JSON-RPC/API/file, no-mutation-replay, cutover legacy và rollback.
  Đây mới là policy/prompt, chưa sửa code/DB hoặc thu hồi phiên người thật.
  Thực thi giao18069/PCserver theo policy17/11, không bắt18079.


- **Hiệu chỉnh đã giao CHG-20261118-024:** AUTH20.0.2.0.1 đọc winner bằng primarycursor mới sau sharedlock (không snapshotRR cũ), dọn document sang trang kết thúc phiên độc lập và bfcache reload; codecfc1af70 đã áp18069/PCserver, giữMFA/HRlock/DEC054. Xem [acceptance](demo/AUTH_SESSION_001_ACCEPTANCE.md); các ca chưa kiểm ghi riêng.

## DEC-056 — Nhập Excel máy tự tạo bảng công, giữ tổng đi muộn nguồn (18/11/2026)

- Người dùng chưa thực thi prompt002; bổ sung vào cùng bản. Kéo-thả/chọn
  Excel xuất máy, hệ thống tự nhận kỳ và nhân viên, xem trước rồi nhập;
  không buộc gõ từng dòng hoặc chuyển template. Hỗ trợ1–3tuần/tháng và phạm
  vi hợp lệ, không cố định7cột hoặc vị trí cột Đi muộn.
- Chốt cuối của người dùng: **08:30–17:00** (thay17:30 vừa nói trước đó),
  **giữ số lần/phút đi muộn trong Excel**, không tính lại theo giờ vào.
  Chưa có dữ liệu từng ngày thì không chia/copy tổng kỳ xuống ngày; số muộn
  phải có kỳ/nguồn, không cộng lặp hoặc chồng tuần-tháng.
- Đã đọc file riêng:39người,kỳ09–15/11; hai dòngVào/Ra, có nhómĐi muộn/Lần/
  Phút. Parser hiện nhận giờ nhưng bỏ tổng; kết quả đọc không là importDB.
  Mã máy dùng mapping HR, không ghép tên hoặc nhầm mãTP00x vớiTP100xx.
- UI gọn: ngày/chi tiết chỉ nhận diện cần thiết và thứ-ngày/giờ vào/ra;
  tổng kỳ chỉ nhận diện và số lần/tổngphút. Không hiện côngngàyđêm/tăngca/
  tổnggiờ/vềsớm/lương; không xóa model/lịch sử đang dùng. Giờ thiếu vẫn
  hiện giờ có thật, không tạo giờra hoặc suy nghỉ từ ôtrống.
- Bổ sung DEC-055; dashboard/ngày-tuần-tháng/API-ready/privacy/quyền admin
  DEC-053/054 giữ nguyên. Mới prompt/tài liệu, chưa application hoặc import.








## DEC-055 — Chấm công gọn theo ngày/tuần/tháng, API máy chuẩn bị sau Excel (18/11/2026)

- **Yêu cầu trực tiếp:** một dashboard tổng nhân viên, người nghỉ hôm nay và
  người đã về, quản lý theo ngày/tuần/tháng; dữ liệu Excel đã import được giữ.
  Chuẩn bị điểm tích hợp API máy để dữ liệu về web trực tiếp về sau.
- Prompt SIMPLE002 (`CLAUDE_HR_ATTENDANCE_SIMPLE_002_DASHBOARD_AND_API_READY.md`, đã lưu lịch sử Git)
  tái sử dụng addon/day/session/mapping HR và cùng DB. UI gọn, sáng, chart rõ,
  filter/list/drilldown cùng nguồn. Các chức năng nâng cao đã có chỉ chuyển
  khỏi menu thường nếu cần, không xóa bảng/data/workflow/lịch sử.
- Định nghĩa trong prompt là hướng triển khai dựa nguồn: nghỉ phải có xác nhận,
  không chấm/nguồn cũ không là nghỉ; latestOUT/IN lại và lịch đủ căn cứ mới xác
  định Đã về, nếu chưa đủ chỉ Đã ghi nhận ra. Phải hiển thị ngày/mốc nguồn và
  không dùng ngày Excel cũ như hôm nay/realtime; người khác đơn vị ngày-người.
- Model session hiện bắt cảIN/OUT nên API-ready phải nhận được punch đơn;
  contract/normalizer/adapter chung là phạm vi chuẩn bị. Chưa có hãng/API/auth/
  chiều sự kiện/lịch ca/network: liveconnector mặc định tắt, không publicwrite
  hoặc giả kết nối. Không làm data lake, payroll, sinh trắc hoặc nghỉ phép phức tạp.
- DEC-053/054 về admin vẫn giữ; không tự cấp quyền trong task chấm công.
  Mới viết prompt/policy, chưa triển khai hoặc nhập lại dữ liệu. Thực thi giao
  từng phần lên18069/PCserver theo policy17/11, không bắt18079/clone/fixturemain.

## DEC-054 — Chỉ admin gốc được cấp hoặc thu hồi admin (18/11/2026)



- **Bổ sung trực tiếp:** admin được cấp không có quyền phân người khác làm

  admin; chỉ admin thật/admin gốc được thực hiện. Đây là ngoại lệ mới của

  DEC-053; không khôi phục ranh giới phòng ban DEC-050.

- Admin được cấp vẫn toàn quyền quản trị nghiệp vụ mọi phòng, kể cả phòng

  mình. Quản lý tài khoản thường/vai trò nghiệp vụ không được làm phát sinh

  admin trực tiếp hoặc gián tiếp. Chỉ admin gốc cấp/thu admin và sửa nguồn

  xác định admin gốc; admin được cấp không tự cấp, cấp tiếp hoặc thu admin khác.

- Bắt buộc kiểm actor admin gốc ở backend, không chỉ ẩn nút hoặc xét nhóm

  system chung. Chặn ledger/group/implied/nested/import/API/sudo và việc

  chiếm credential/source admin gốc. Công cụ sửa security/chạy code/cài module

  có thể vòng qua ngoại lệ này dành admin gốc; nghiệp vụ không bị hạn chế phòng.

- Prompt ADMIN-FULL-001 (`CLAUDE_ADMIN_FULL_001_SECOND_ADMIN.md`, đã lưu lịch sử Git) đã sửa

  tại cùng file; đoạn cũ cho admin thứ hai cấp tiếp không còn hiệu lực.

  Giữ migration grant đang hiệu lực khi giao Claude thực thi, provenance và

  thu hồi về quyền nghiệp vụ hợp lệ. Lượt chốt này chưa sửa runtime/người thật.



- **Triển khai runtime ADMIN-FULL-001:** Đã áp tại `custom_addons/tp_admin_delegation` `20.0.2.0.0` trên cả `18069` và `PC server` (commit ứng dụng `bec79ccb`, `CHG-20261118-012` / `CHG-20261118-015`, backup `18069` `.local/admin-full001/backup-af001-20261118T120130` & `PC server` `C:\TANPHAT-backups\admin-full001\af001-20261118T122710`; đã nâng tự động `uid=43` sang `group_full_admin`, seed `group_original_admin` cho `uid=2`; xem [nghiệm thu](demo/ADMIN_FULL_001_ACCEPTANCE.md)).

## DEC-053 — Người được cấp admin có toàn quyền như admin hiện tại (18/11/2026)



- **Yêu cầu trực tiếp mới:** tài khoản được cấp quyền admin là admin thứ hai,

  toàn quyền như admin thật, không ràng buộc phòng ban. Áp cả phòng của chính

  họ, phòng khác, dữ liệu chung và chức năng quản trị mà admin hiện tại có.

- **Thay DEC-050 ở phần xung đột:** bỏ own-department baseline và chỉ-other-

  department khi user đã là full admin; không giữ nhãn delegate nhưng quyền

  thực chỉ đọc/adapter hạn chế. **Ngoại lệ theo bổ sung DEC-054:** admin được

  cấp không cấp/thu quyền admin; chỉ admin gốc quản lý thẩm quyền đó. Các

  nghiệp vụ và phòng ban còn lại vẫn theo DEC-053.

- Chức danh/phòng nhân viên không tự đổi khi cấp admin. Thu hồi bỏ quyền admin

  được quản lý và giữ quyền nghiệp vụ hợp lệ. Workflow/validation mà admin

  hiện tại cũng phải tuân thủ và bảo vệ user hệ thống/admin cuối vẫn giữ.

  Không phải cấp UID1/SSH/PostgreSQL hay bỏ quyền riêng tư của nhân viên thường.

- Người dùng giao viết prompt triển khai (`CLAUDE_ADMIN_FULL_001_SECOND_ADMIN.md`, đã lưu lịch sử Git).

  Khi giao Claude thực thi, chuyển các grant hiện đang hiệu lực sang mô hình

  full admin theo yêu cầu này; không tạo thêm người hoặc tự chọn user mới.

  Native groups/quyền phải có nguồn gốc để thu hồi đúng, không restore snapshot

  nhóm cũ đè thay đổi vai trò hợp lệ trong lúc là admin.

- **Trạng thái:** chính sách đã được người dùng chốt; lượt này mới tài liệu,

  chưa đổi application, nhóm người thật, grant hoặc dữ liệu. Policy17/11 tiếp

  tục áp: push/deploy từng phần hoàn tất, không bắt18079; backup/kiểm/rollback.



## DEC-051 — Mỗi hạng mục hoàn tất push Git và deploy PCserver, bỏ cổng18079 (17/11/2026)







- **Yêu cầu trực tiếp:** "làm đến đâu thì pushgit và deploy lên pc sever luôn",



  "ko cần test trên cổng18079 nữa". Áp dụng từ nay cho hạng mục được giao,



  không xin lại quyền push/deploy cùng scope; không ép testDB/cổng khác thay thế.



- Cập nhật [quy trình giao bản](operations/TP_CONTINUOUS_DELIVERY_POLICY.md),



  AGENTS và workflow. Hạng mục hoàn tất có thể dùng được; không push code dở,



  foreign diff/secret hoặc tự code ý tưởng. Vẫn backup trước đổi dữ liệu/quyền,



  kiểm cú pháp/phạm vi và kiểm nhanh public sau áp, sửa/rollback nếu lỗi.



- Không xóa DBtest, mở private file, đoán grant người thật hoặc tự quyết



  nghiệp vụ còn thiếu; phiên chính tiếp tục điều phối. Chỉ thị mới thay



  hạn chế no-push/test-only/chờ rollout cũ cho đúng scope được giao.







## DEC-052 — Ý tưởng bảng công và HR chỉ đọc cho mọi nhân viên (17/11/2026)







- **Yêu cầu trực tiếp:** quản lý công trong Nhân sự và Công của tôi trong



  Hồ sơ cá nhân; mọi nhân viên vào module HR chỉ đọc, xem thông tin đồng



  nghiệp và công của người khác, ẩn hợp đồng/thông tin quan trọng.



- [Thiết kế sơ bộ](architecture/TP_HR_ATTENDANCE_AND_DIRECTORY_DRAFT.md)



  giữ một nguồn employee/account/công, chia sẻ nội bộ có xác thực và quyền



  field/file/export ở backend. Danh sách trường cá nhân công khai là đề



  xuất chưa duyệt; không suy được xem CCCD/ngân hàng/lương/lý do nghỉ riêng.



- Chưa code/cấp quyền/nhập công. Nguồn/ca/cách tính/người duyệt/chốt/export



  và tự sửa Hồ sơ cá nhân cần chốt trong đặc tả sau.







**Addendum theo yêu cầu prompt17/11 — CHG-20261117-091:** người dùng đã giao



prompt triển khai (`CLAUDE_HR_ATTENDANCE_001_AND_DIRECTORY_READONLY.md`, đã lưu lịch sử Git).



Mặc định whitelist công việc và công ngày, private trường chưa rõ tiếp tục



ẩn; nhân viên chỉ xem danh bạ/công đồng nghiệp, export người khác chưa mở,



self-service bản thân giữ allowlist cũ. Ca/lịch/chốt/reviewer cần cấu hình,



thiếu policy thì chưa xác nhận, không dừng phần đọc/import hoặc tự giả công.



Đây là chi tiết triển khai được đề xuất, không khẳng định policy runtime đã



đổi. Phiên thực thi S1–S4 push/deploy từng phần theo DEC-051, không18079.







## DEC-050 — Quản trị được ủy quyền giữ quyền nghiệp vụ tại phòng mình (17/11/2026)



**Đã được DEC-053 thay ở phần giới hạn phòng/quyền admin từ18/11/2026.**

Phần dưới giữ để truy vết quyết định cũ, không dùng làm yêu cầu quyền mới.







- **Yêu cầu trực tiếp:** admin cấp/thu quyền quản trị cho người dùng; được xem



  phòng khác và thao tác như admin nhưng tại phòng mình giữ quyền nghiệp vụ



  cũ, không tự thăng chức vụ. Người dùng yêu cầu prompt, chưa chọn user nhận.



- **Thiết kế đề xuất:** tách admin chính và quyền quản trị được ủy quyền;



  chỉ admin chính cấp/thu, delegate không sửa security/admin/self/identity



  để vượt baseline. Company/department lấy từ nguồn record/HR hiện hành,



  không từ URL; đa phòng/nguồn giao thoa giữ baseline, thu hồi hiệu lực request



  sau commit. Không thể dùng superuser toàn quyền rồi bảo đảm tự giới hạn.



- **Bổ sung trực tiếp:** kiểm ảnh HR và tài liệu sau deploy public; không



  kết luận nguyên nhân từ placeholder hoặc mở private file để sửa hiển thị.



  GET anonymous login/logo/favicon200 chưa chứng minh avatar/tài liệu đúng;



  probe auth sau đó tìm thấy ảnh gốc tải0byte dù blob local khớp metadata,



  nên phải kiểm origin filestore/mount/log trước khi kết luận nguyên nhân.



- **Phạm vi lượt này:** prompt (`CLAUDE_ADMIN_DELEGATE_001_AND_PUBLIC_FILES.md`, đã lưu lịch sử Git)



  và probe đọc; không sửa application/nghiệp vụ/config/quyền/server. Ma trận chi tiết và



  phân loại chức năng hệ thống nguy hiểm là đề xuất triển khai, không phải



  bằng chứng các account hiện tại đã có policy đó. Giao code/test trước,



  không suy quyền đổi người thật/production từ deployment branding cũ.







## DEC-049 — Nhận diện sản phẩm và URL công khai theo TANPHAT ONE (17/11/2026)







- **Yêu cầu trực tiếp:** người dùng muốn bỏ chữ/logo Odoo trên giao diện, title



  và URL người dùng nhìn thấy của hệ thống đã deploy; giao viết prompt triển khai.



  Tên sản phẩm TANPHAT ONE và credit **Phát triển bởi TADIC** tiếp tục dùng.



- **Phạm vi đã làm:** prompt BRAND-WHITELABEL-002 (`CLAUDE_BRAND_002_WHITE_LABEL_AND_URLS.md`, đã lưu lịch sử Git),



  source review và một GET login công khai xác nhận SSR title Odoo; chưa sửa



  application hoặc deploy. Không coi yêu cầu viết prompt là lệnh thay router server ngay.



- **Đề xuất kỹ thuật cần kiểm trước triển khai:** prefix `/app`, login `/dang-nhap`,



  alias/controller + router/caller + title/PWA/proxy theo extension custom;



  giữ URL cũ/auth/session/ACL/file/RPC, test trước và release/rollback rõ.



  Slug/kiến trúc trên là đề xuất, không ghi thành lựa chọn người dùng đã chỉ định.



- **Giới hạn:** branding UI/điều hướng không bảo đảm không thể nhận diện engine



  qua DevTools/protocol/source. Không xóa license/copyright/technical namespace



  cần thiết, không đổi model/XML ID hay global replace `odoo`. Không thay dữ



  liệu/user/grant/workflow để che nhận diện.



- **Trạng thái:** CHG-20261117-001, PROMPT_READY_NOT_IMPLEMENTED; cần code/test,



  source/server inventory và quyền áp dụng task thực tế trước rollout public.







## DEC-048 — Báo cáo toàn công ty dùng chung dữ liệu và luồng tổng hợp (16/11/2026)







**Bổ sung trực tiếp CHG-20261116-006:** người dùng yêu cầu viết prompt triển khai



**full module**, gồm dashboard sáng/đẹp với biểu đồ lớn rõ, hover/animation,



bảng không chồng chéo và bộ lọc theo nội dung trên mọi tab; dữ liệu đồng bộ



cùng một DB trong từng môi trường. Được đề xuất/thực hiện thêm tính năng hữu



ích phù hợp module. Prompt thực thi R0–R5 (`prompts/CLAUDE_CORP_REPORT_001_FULL_MODULE.md`, đã lưu lịch sử Git)



đã lưu; lượt điều phối chưa triển khai code. Các default lịch/thẩm quyền kỹ



thuật dùng cho cấu hình/test không phải policy/grant người thật. Chưa có yêu



cầu áp module Báo cáo lên main18069; ngoại lệ Kho không tự mở rộng.







**Bổ sung trực tiếp CHG-20261116-005:** phải đề ra mục tiêu quý trước, phân rã



thành kế hoạch tháng rồi kế hoạch tuần. Kế hoạch đi quý → tháng → tuần;



kết quả tổng hợp tuần → tháng → quý để đối chiếu mục tiêu. Mỗi kế hoạch con



liên kết cha, có người chịu trách nhiệm/đầu ra/hạn; công ty-phòng-cá nhân là



trục phân công, không đồng nhất với ba loại kỳ. Không tự chia đều chỉ tiêu,



ghi đè baseline hoặc coi việc phát sinh là mục tiêu gốc đã hoàn thành. Đề xuất



lộ trình cập nhật R0–R5: xây mục tiêu/phân rã trước báo cáo; kế hoạch được chốt



và điều chỉnh theo quyền có lịch sử, chi tiết thẩm quyền cần xác nhận.







- **Yêu cầu trực tiếp:** phân tích hai báo cáo Word, định hướng phân hệ báo cáo



  cho mọi phòng ban, cá nhân/trưởng phòng/phòng và lãnh đạo xem theo tuần,



  tháng, quý; dữ liệu đồng bộ toàn hệ thống.



- **Đã xác nhận qua trả lời trong chat:** nhân viên nộp báo cáo tuần; cá nhân



  lập tháng/quý khi được yêu cầu; trưởng phòng tổng hợp phòng/nộp tháng-quý;



  lãnh đạo xem, nhận xét và giao việc tiếp theo. Cho người phụ trách nhập số



  tài chính tổng hợp chưa có trên Odoo, kèm nguồn và xác nhận, chỉ người có



  quyền phù hợp được xem. Chưa xác nhận lịch nộp, reviewer/publisher hay grant



  cho tài khoản lãnh đạo cụ thể.



- **Thiết kế đề xuất:** [CORP-REPORT-001](architecture/TP_COMPANY_REPORTING_001_DESIGN.md),



  một chức năng Báo cáo native/cùng DB/identity, mẫu chung và section đặc thù



  phòng; source tự động + số nhập có nguồn + nhận xét, lưu phiên bản đã gửi/



  chốt. Addon `tp_reporting`, UI/schema/role/state/lộ trình R0–R5 là đề xuất,



  chưa code hoặc coi là policy doanh nghiệp đã ban hành.



- **Ranh giới:** báo cáo tháng Phòng Thiết kế và báo cáo SXKD 9 tháng cấp công



  ty có phạm vi khác nhau; 9 tháng là lũy kế, không là quý III. Giữ phân biệt



  sản lượng/nghiệm thu/đề nghị thanh toán/doanh thu/thực thu. Quyền báo cáo



  không tự mở source/files/tiền/HR; không phê duyệt nghiệp vụ gốc từ báo cáo.



- **Trạng thái:** CHG-20261116-004/005 phân tích, CHG-006 lưu prompt full module;



  chưa triển khai/nhập Word,



  đổi runtime/DB/user/quyền hoặc deploy. Ngoại lệ main trực tiếp của Kho không



  tự áp sang task Báo cáo. Luồng Kho CHG-003 còn chờ admin nghiệm thu riêng;



  không commit/push.







## DEC-047 — Kho đơn giản: thiết bị, người giữ và yêu cầu đề xuất (16/11/2026)







**Bổ sung xác nhận CHG-20261116-002, trước khi người dùng chạy prompt:** máy



thay thế chỉ là máy trong kho và không có người giữ hiện tại. Máy có người



giữ không được dùng để đổi/gán, kể cả cùng người hoặc người đã nghỉ việc;



không đổi chéo. Chọn trên UI và xác nhận backend đều bắt buộc cùng điều kiện,



kiểm lại sau khóa/version. Nếu bị gán trong lúc đang chọn, từ chối và giữ máy



cũ nguyên trạng. Thu gọn còn Gán/Đổi/Trả kho; không nút Chuyển người dùng trực



tiếp, cần trả kho thực tế rồi gán cho người khác. Không tự bỏ người giữ hoặc



sửa sở hữu pháp lý để làm máy đủ điều kiện. Lượt này chỉ sửa prompt/docs.







- **Nguồn đã xác nhận:** người dùng yêu cầu viết prompt sửa toàn bộ Kho để biết



  ai dùng máy gì/phòng nào/thông tin máy, chọn thiết bị có sẵn để gán/đổi,



  trả kho khi đổi máy/nghỉ việc, bỏ tab không cần và giữ yêu cầu đề xuất.



- **Thiết kế thực thi trong phạm vi đã giao:** chỉ hai mục `Thiết bị` và



  `Yêu cầu đề xuất`; một bảng thiết bị có bộ lọc Tất cả/Đang sử dụng/Trong kho.



  Gán, đổi, thu hồi bằng popup ngắn; phiếu và lịch sử tự ghi



  qua backend hiện có. Đổi máy là một transaction; chọn HR/máy bằng ID, không



  nhập tên tay hoặc tạo bản sao. Một nhân viên được giữ nhiều thiết bị.



- **Thay phạm vi UI cũ:** bỏ dashboard/tab nghiệp vụ kho sâu khỏi điều hướng



  hoạt động, thay nhóm sidebar Quản trị dữ liệu trong DEC-045/UI-001/UI-002.



  Không xóa bảng/bản ghi/lịch sử/nguồn nhập; trường hợp dùng chung/chưa rõ/sửa



  ngoài/ngừng quản lý vẫn truy cập phù hợp, không ép thành hai trạng thái giả.



  Trả kho không đồng nghĩa máy tốt; nghỉ việc/khóa account không tự giả đã trả.



- **Giữ nguyên:** cùng DB/HR, admin-only, phân quyền backend, DEC-044 bộ lọc và



  DEC-046 Quay lại; chỉ đạo EQUIP main18069 sau backup, không18079/bộ test riêng,



  không fixture/nhập lại; không mở self-service, BASE/mua/duyệt chi/kế toán.



- **Trạng thái:** CHG-20261116-001/002 chỉ prompt (`CLAUDE_EQUIP_SIMPLE_003.md`, đã lưu lịch sử Git)



  và tài liệu; chưa triển khai, không thay dữ liệu/quyền/runtime, không commit/push.







## DEC-046 — Quay lại thống nhất ở mọi màn chi tiết (15/11/2026)







- **Yêu cầu trực tiếp:** người dùng muốn nút Quay lại khi mở bất kỳ chi tiết



  nào, áp dụng toàn hệ thống. Hướng sản phẩm đã xác nhận; chi tiết triển khai



  trong prompt (`CLAUDE_EQUIP_UI_002_USERS_AND_GLOBAL_BACK.md`, đã lưu lịch sử Git) chưa code.



- **Thiết kế giao thực hiện:** một nút cùng format trên native form/custom



  detail đang cài, bao gồm HR/KH-KD/Kho và app/cấu hình có quyền. Reuse action



  stack/breadcrumb để về đúng màn giữ filter/page; fallback deep link đúng



  scope. Popup giữ Đóng/Hủy đúng ngữ cảnh, bảo vệ chưa lưu, không history.back



  mù/forceLeave, không tạo trùng nút HR hoặc cache PII qua logout.



- **Ghi nhớ cho phát triển:** component/helper dùng chung trong addon chung



  hiện có, không sửa core hoặc làm router mới. Inventory từng loại detail,



  coverage và giới hạn trước báo toàn hệ thống; màn mới áp cùng quy ước.



- **Trạng thái:** CHG-20261115-001 lập prompt; CHG-20261115-002 đã triển khai



  trên main 18069 (`tp_web_home` 20.0.1.8.0, `tp_hr_workspace` 20.0.1.11.5),



  quy ước và inventory tại [UI-BACK-001](ui/UI_BACK_001_STANDARD.md). Màn mới



  đăng ký fallback qua `tp_back_fallbacks`, không tự vẽ nút. KH-KD/hợp đồng chưa



  quan sát có dữ liệu; chờ người dùng xem trực quan.







## DEC-045 — Chuẩn bị kho thiết bị văn phòng dùng chung dữ liệu và giao diện (14/11/2026)







**Làm rõ danh sách CHG-20261115-001:** Thiết bị & người sử dụng chỉ gồm máy



gắn nhân viên xác định, không lẫn stock; dùng loại/tình trạng/ghi chú và HR ID/



phòng ban hiện tại. Thiết bị dùng chung/chưa rõ/tồn vẫn còn lối xem phù hợp,



không đổi dữ liệu để tách UI. Prompt EQUIP-UI-002 (`CLAUDE_EQUIP_UI_002_USERS_AND_GLOBAL_BACK.md`, đã lưu lịch sử Git)



thay cách dùng list tổng cho menu người sử dụng trong prompt cũ; kèm nâng tiếp



dashboard và DEC-046 Quay lại dùng chung. Chưa triển khai trong CHG-001;



đã áp main 18069 ở CHG-20261115-002 (`tp_equipment` 20.0.1.4.0): list người sử



dụng 26 dòng có nhân viên HR, menu dùng chung/chưa rõ người và tất cả hồ sơ.







**Điều chỉnh giao diện CHG-20261114-013:** người dùng yêu cầu đơn giản hóa kho,



ưu tiên ai sử dụng/thiết bị tồn/đề xuất mua; giao diện sáng nhiều màu, biểu đồ



lớn ở đầu, bảng rõ không đè ô, filter thiết kế lại và bỏ preset trong ô search.



Prompt EQUIP-UI-001 (`CLAUDE_EQUIP_UI_001_SIMPLIFY_AND_REDESIGN.md`, đã lưu lịch sử Git)



đề xuất bốn mục chính và nhóm nâng cao đóng; không xóa dữ liệu/chức năng nền.



Đây là phạm vi UI mới, chưa triển khai trong CHG-013. Giữ admin-only, admin



ghi nhận nhu cầu nhân viên; không mở thêm role/portal. Bộ lọc chủ động vẫn theo



DEC-044, chỉ thu gọn trình bày riêng EQUIP; scope/backend không bị xóa khi bỏ



chip mặc định. Giữ chỉ đạo main trực tiếp/backup/không18079 hoặc bộ test.







**Phạm vi nhập mới CHG-20261114-011:** người dùng đã giao nhập dữ liệu thật từ



hai file local `C:\2026_tanphat_cntt_thiet-bi_0611.xlsx` và



`C:\TP_TBCNTT_De xuat mua mới.xlsx` lên main18069; đường dẫn đề xuất gửi lặp



không tạo nguồn thứ ba. Prompt nhập (`CLAUDE_EQUIP_DATA_001_IMPORT_REAL.md`, đã lưu lịch sử Git)



thay hạn chế chưa nhập nguồn của lượt code trước trong riêng hai file này.



Backup mới, cùng DB/HR/admin-only, không18079/bộ test theo yêu cầu; apply và



đăng ký phần đủ điều kiện, giữ phần chưa rõ, không biến đề xuất thành tồn hoặc



duyệt mua. CHG-011 mới chuẩn bị tài liệu, chưa nhập hoặc sửa application.







**Chỉ đạo mới nhất CHG-20261114-009:** người dùng yêu cầu triển khai trực tiếp



18069, bỏ môi trường test 18079 và bộ kiểm thử riêng cho EQUIP-001, lỗi phát



sinh sửa trực tiếp. Thay cổng test-first/test-only của prompt cũ trong riêng



task này; không cần hỏi lại quyền áp main. Backup DB+filestore, giữ dữ liệu/



tài khoản, cài/upgrade đúng dependency và mở module admin để xem ngay. Không



tuyên bố đã test khi bỏ test; không tự bulk nhập nguồn thật/tạo fixture, mở



quyền non-admin hoặc duyệt chi/kế toán từ quyền code. Phiên điều phối chỉ sửa



prompt/tài liệu, chưa thực thi deploy trong CHG-009.







**Làm rõ theo yêu cầu tiếp theo, CHG-20261114-007:** một module riêng **Kho thiết



bị văn phòng**, addon `tp_equipment`, thẻ/icon/menu/dashboard/sidebar riêng;



chỉ admin `base.group_system` truy cập/quản lý theo company/scope. HR/KH-KD/



technician/staff không phải admin không được xem/thao tác kể cả qua native RPC,



file/chatter/public HR. Vẫn dùng chung database và liên kết employee/department



gốc. Thay phương án nhiều role/self-service trong bản thiết kế đầu; chưa code.







- **Nguồn yêu cầu đã xác nhận:** người dùng giao đọc hai workbook thiết bị/



  đề xuất mua tại NAS, phân tích kỹ và viết prompt xây kho thiết bị văn phòng,



  dùng chung database/dữ liệu đồng bộ, đủ thao tác và giao diện giống nền HR/



  KH-KD, đẹp/trực quan, có hover/animation. Lượt này là chuẩn bị, không giao phiên



  điều phối sửa application code hoặc nhập dữ liệu thật.



- **Thiết kế đề xuất:** [blueprint EQUIP-001](architecture/TP_EQUIPMENT001_BLUEPRINT.md)



  gồm danh mục/tiếp nhận, cấp–thu hồi–điều chuyển–mượn/trả, sửa/nâng cấp, đề xuất,



  kiểm kê và báo cáo. Tái sử dụng maintenance gốc, cầu nối HR có scope riêng và



  native OWL/QWeb/SCSS; không DB riêng hay danh tính bản sao. Capability, state



  và schema trong blueprint là thiết kế cần AT/test, chưa phải policy công ty.



- **Phân biệt:** dòng đề xuất không là thiết bị đã mua, footer ký không chứng



  minh đã duyệt; còn mapping/thẩm quyền/ngày/serial/giá cần xác minh. Dịch vụ,



  tài sản cá nhân/thuê và thiết bị công ty có ý nghĩa khác nhau. Không mở



  kế toán/khấu hao/thanh toán/phê duyệt chính thức từ hai workbook.



- **Bàn giao ban đầu, cổng môi trường đã được CHG-009 thay thế ở trên:**



  prompt (`CLAUDE_EQUIP_001_OFFICE_EQUIPMENT.md`, đã lưu lịch sử Git) cho S0 và EQUIP-001a–e,



  AT-E01–18 nay là tiêu chí hành vi, không bắt viết/chạy test. Phân tích thật ở `.local/`



  ignored; không đưa workbook/raw/PII/IP/giá thật vào Git.







## DEC-044 — Mọi bảng có bộ lọc đúng nội dung, dùng làm cổng cho phòng ban mới (14/11/2026)







- **Nguồn xác nhận:** người dùng yêu cầu tất cả bảng toàn hệ thống có bộ lọc



  riêng theo nội dung, phân tích/viết prompt và lưu để không bỏ sót khi phát



  triển phòng ban khác. Yêu cầu sản phẩm đã xác nhận; chi tiết tương tác/field



  trong đặc tả là phương án triển khai cần kiểm trên source và test.



- **Quyết định:** áp dụng [quy chuẩn](ui/TP_TABLE_FILTER_STANDARD.md) và



  [inventory](ui/TP_TABLE_FILTER_INVENTORY.md) cho list, bảng con, popup,



  smart button, lịch sử, báo cáo và ứng dụng native đang dùng. Một cách thao tác



  chung; tiêu chí theo từng bảng/action, không áp cùng một bộ lọc vô nghĩa.



  Cổng phát triển bảng/phòng ban mới phải có mapping, security, paging/count/



  export, mobile và bằng chứng; ngoại lệ N/A có lý do và role review.



- **Kiến trúc:** kế thừa DEC-030/023, native Odoo và backend enforce scope/quyền;



  tái sử dụng SearchModel/search view/công cụ HR–KH-KD. Không tạo state/engine



  nghiệp vụ, frontend độc lập hoặc mở grant tiền chỉ để thêm filter.



- **Trạng thái:** CHG-20261114-005 chỉ lập tài liệu/prompt `SPEC_READY`, không



  sửa application code/runtime/dữ liệu. Prompt (`CLAUDE_UI_TABLE_FILTER_001.md`, đã lưu lịch sử Git)



  giao triển khai trên test 18079 khi người dùng đưa cho Claude; áp main 18069



  là bước được giao riêng. Không thay thế nghiệm thu hình thức/nghiệp vụ/pilot.







## DEC-043 — Thống nhất Trang chủ dùng chung, điểm truy cập danh tính theo ngữ cảnh và UserMenu chỉ còn Đăng xuất (14/11/2026)







- **Bối cảnh:** Trước đây `tp_web_home` tách hai cây giao diện Trang chủ theo `this.isAdmin()` (`UI-HOME-003` cho non-admin và `UI-HOME-004`/`005` cho admin), `UserMenu` còn nhiều mục phụ (`Tài khoản và tùy chọn`, `Hỗ trợ`, `Shortcuts`, `Online`, `My Subscription`, phần lặp tên), đồng thời sidebar HR và KH-KD có nút `"Tài khoản"` mở preferences song song với cụm người dùng trên navbar.



- **Quyết định:**



  1. Dùng một template và hệ lưới Trang chủ thống nhất (`#tp-unified-home`, nền gradient sáng xanh + sóng nhẹ, tiêu đề `"Trang chủ"` / `"Không gian làm việc của TANPHAT ONE"`, lưới 3 cột desktop giữ nguyên kích thước thẻ đơn lẻ); nội dung các nhóm (`Phòng ban và đơn vị`, `Nhân sự và tuyển dụng`, `Công cụ cá nhân`) và công cụ/placeholder quản trị do menu server + `user.isSystem` quyết định; bỏ fallback `hr.menu_hr_root` ở mục `Quản lý nhân sự` để không lộ thẻ HR cho người không có quyền workspace HR. (Cập nhật phần tách layout của `DEC-031`/`DEC-036`, giữ nguyên nguyên tắc quyền backend).



  2. Mỗi màn hình chỉ giữ **một** điểm truy cập danh tính: Trang chủ & ứng dụng native dùng `UserMenu` trên navbar; workspace HR & KH-KD dùng component dùng chung `<TpUserAccountMenu>` ở cuối sidebar (hỗ trợ `.is-rail` và mobile drawer) và ẩn cụm `.o_user_menu` / `.o_mobile_menu_toggle` ở navbar theo class `body.o_tp_hr_shell, body.o_tp_kd_shell`. Không tạo addon mới hay dependency vòng: dịch vụ `tp_identity` và component đặt trong `tp_web_home`.



  3. Dropdown người dùng (navbar, `BurgerUserMenu` và sidebar) trình bày đúng 2 mục theo xác nhận của người dùng: **`Thông tin cá nhân`** (mở màn hình tự phục vụ `tp_hr_workspace.action_my_profile` tại `/odoo/my-profile` qua registry `tp_personal_profile`, fallback `res.users` `action_get` cho tài khoản chưa gắn nhân sự; cho phép nhân viên xem toàn bộ 6 tab kể cả hợp đồng ở chế độ chỉ đọc + tải bản lưu của chính mình qua `/tp_hr/my_contract/...`, đồng thời chỉnh sửa các trường cá nhân trong allowlist và đồng bộ trực tiếp về hồ sơ `hr.employee` + ảnh đại diện của Admin HR; khóa chặt `Họ tên`, `mã NV`, `phòng ban`, `chức vụ`, `hợp đồng`, `phân quyền` ở backend) và **`Đăng xuất`** (`performNativeLogout()`, tái sử dụng `/web/session/logout` + CSRF + service worker, giữ nguyên `im_status` & systray).







## DEC-042 — Xóa vĩnh viễn nhân viên có xác minh lại mật khẩu quản trị (12/11/2026)







Yêu cầu trực tiếp HR-DELETE-010, không commit/push. Thay DEC-041 phần “chỉ xóa



hồ sơ nhập nhầm”: admin chủ động chọn hồ sơ → Tác vụ → “Xóa vĩnh viễn nhân viên”



xóa thật `hr.employee` (không lưu trữ, không còn trong danh sách đang dùng/lưu



trữ, tìm kiếm, xuất dữ liệu). “Lưu trữ” vẫn là thao tác riêng; xóa không bao giờ



tự đổi thành lưu trữ. Nguồn Excel, mã nguồn và sidecar tự sinh không chặn xóa.



Mã/ưu tiên mã nhân viên của DEC-041 giữ nguyên: mã TP đã xóa không bao giờ cấp lại.







Quyền: chỉ `base.group_system` có quyền quản lý nhân sự, hồ sơ trong công ty đang



chọn, phiên HTTP hợp lệ của chính tài khoản đó; không nhận cờ admin từ frontend.



Mật khẩu: admin đang đăng nhập nhập lại mật khẩu của chính mình trong yêu cầu cuối



cùng; backend gọi native `_check_credentials` bên trong native `_assert_can_auth`



(dùng chung giới hạn thử sai/cooldown của đăng nhập), mỗi lần xóa kiểm lại, không



dùng lại 10 phút của `check_identity`, không ghi timestamp xác minh chung. Mật



khẩu chỉ ở state giao diện và request kiểm tra, xóa khỏi state khi gửi/đóng; không



lưu DB/transient/context/log/audit/URL.







Quan hệ: dòng sở hữu (phiên bản hồ sơ, kỹ năng, quá trình, địa điểm, nghỉ việc,



resource) và chatter/người theo dõi/hoạt động/tệp/xmlid của chúng bị xóa qua ORM,



không xóa blob vật lý trực tiếp. Dòng nhập, lô và file Excel giữ (dòng chỉ bỏ liên



kết, giữ mã nguồn); nhập lại danh tính đã xóa thành xung đột. Liên hệ công việc



riêng không còn dùng thì xóa, còn dùng thì giữ. Dữ liệu nghiệp vụ độc lập (quản lý



trực tiếp, quản lý phòng ban, chấm công, chi phí...) chặn kèm model, số lượng và



gợi ý; không gỡ FK, không cascade, không tự đổi người phụ trách.







Tài khoản: mặc định giữ nguyên; nếu tài khoản còn vai trò/phân công/quyền dự án,



KH-KD hoặc nhóm kinh doanh thì phải chọn “Xóa hồ sơ và khóa tài khoản” (khóa,



tăng revision để kết thúc phiên, tắt vai trò/phân công/quyền trong công ty, gỡ



nhóm nhân viên phạm vi) hoặc hạ quyền trước. Không khóa/xóa tài khoản hệ thống,



root, admin, chính mình hoặc có công ty ngoài phạm vi; không xóa tài khoản.







Thực thi: preview có digest; yêu cầu cuối khóa advisory theo công ty và `FOR



UPDATE` hồ sơ/resource/tài khoản, tính lại kế hoạch, so với preview và dữ liệu đã



commit (cursor đọc riêng); lệch thì từ chối cả lô. Lô một xác nhận, tất cả-hoặc-



không; `request_id` duy nhất cho mỗi hộp thoại nên bấm lặp/thử lại không xóa hai



lần. Audit bền vững (`tp.hr.employee.audit`, không FK) ghi người làm, lý do, mã,



mã nguồn, phòng/chức vụ, tài khoản và lựa chọn, phần đã xóa/giữ, request; không



ghi mật khẩu hoặc toàn bộ thông tin cá nhân; không ai sửa/xóa audit.







## DEC-041 — Xóa hồ sơ nhập nhầm, mã nhân viên và mật độ giao diện (12/11/2026)







> Phần xóa hồ sơ của quyết định này được thay bằng DEC-042 (HR-DELETE-010); phần mã nhân viên và mật độ giao diện giữ hiệu lực.







Yêu cầu trực tiếp HR-CORRECTION-008, không commit/push. Hồ sơ nhân viên chỉ xóa



vĩnh viễn qua “Xóa hồ sơ nhập nhầm”: admin hệ thống cùng công ty, backend kiểm



từng hồ sơ, lý do bắt buộc, lô tất cả-hoặc-không, audit độc lập còn sau khi xóa.



Chỉ hồ sơ nhập tay chưa dùng (không roster/tài khoản/vai trò/phân công/quyền/tài



liệu/trao đổi/lịch sử/tham chiếu); còn lại lưu trữ. Không Delete native, không



context bypass, không cascade user/partner/tài liệu/nghiệp vụ. Lưu trữ tách khỏi



khóa tài khoản.







Mã nhân viên `TP` + số: mã hợp lệ cao nhất (gồm lưu trữ và audit) + 1, không dùng



ID, không đánh lại, không tái dùng, chấp nhận khoảng trống; mã roster giữ. Mã sai



chỉ sửa cho hồ sơ nhập tay chưa dùng, có audit; xung đột chỉ báo cáo.







Việt hóa qua catalog/template Odoo, không thay chữ DOM lúc chạy; tên sản phẩm,



mã, login giữ. Thu gọn bằng token SCSS dùng chung, không zoom/scale/root font;



sidebar giữ nguyên; mobile ≥44px. Chi tiết:



[acceptance](demo/HR_CORRECTION_008_ACCEPTANCE.md).







## DEC-040 — Danh tính chung và chuyển phòng tức thời (12/11/2026)







Yêu cầu trực tiếp IDENTITY-ORG-001 cho phép phiên chính triển khai/test/backup/



restore kiểm chứng/áp main, không commit/push; ngoại lệ điều phối chỉ task này.



HR quản lý tên chính thức/phòng/chức vụ hiện hành; user/partner giữ danh tính



tài khoản, không đổi login/auth. Ảnh hai chiều qua mapping ID duy nhất, giữ ảnh



thật; xung đột cần admin chọn. Không public private_email hoặc sửa partner khách.







Admin chuyển phòng qua preview/lý do/locks/audit nguyên tử, default staff, HEAD



chọn rõ/unique incumbent. Mặc định revoke HEAD cũ và kết thúc scope cấp riêng;



kiêm nhiệm chỉ giữ sau xác nhận. Workspace là cửa vào, data/tiền theo capability.



History/future không làm đổi scope current; chưa điều chuyển hẹn ngày/khác công ty.



Menu/action/backend/session enforce cùng scope, không cần restart mỗi chuyển.



Nguồn, giới hạn và kết quả: [identity](architecture/TP_IDENTITY_ORG_001.md).







Ghi quyết định hiện hành, lý do và phạm vi. Khi thay đổi, thêm bản thay thế và chỉ rõ quyết định bị thay; không sửa lịch sử thành điều chưa từng được chọn.







## DEC-039 — Tài khoản cá nhân và quản trị HEAD trong HR (12/11/2026)







**Tinh chỉnh CHG-20261112-007:** yêu cầu trực tiếp chỉ đặt Đổi chức vụ trong



chi tiết nhân viên, bỏ khỏi danh sách. Mỗi company/phòng chỉ một HEAD active;



phải hạ người hiện tại trước khi bổ nhiệm nhân viên khác, không tự thay thế.



Wizard báo rõ người hiện tại, kiểm preview/apply và unique index ở backend



chặn cả provisioning trực tiếp/reactivation/race. Role chưa thu hồi vẫn giữ



vị trí dù user khóa hoặc ngày hiệu lực chưa tới/hết; job HR không tự cấp quyền.



Không thay role/chức vụ người thật để test, giữ ngoại lệ thực thi trong task HR.







**Tinh chỉnh CHG-20261112-006:** phản hồi "nâng/hạ chức vụ ở đâu, làm dễ hiểu"



đưa Đổi chức vụ ra danh sách và đầu hồ sơ. Tái dùng role wizard, tách rõ đổi



chức vụ HR (lý do/preview/audit, không đổi quyền, dùng được khi chưa account)



và Bổ nhiệm/Chuyển về nhân viên KH-KD (quyền backend hiện hành, optional đổi



cả chức vụ nguyên tử). Không mở ma trận quyền phòng khác hoặc suy quyền theo



tên chức vụ. Tiếp tục quyền thực thi/test/áp main trong cùng task HR.







**Tinh chỉnh theo phản hồi người dùng — CHG-20261112-005:** form tạo tài khoản



có tên đăng nhập, mật khẩu và nhập lại mật khẩu trên cùng màn hình, nhãn/chú



thích rõ và thông báo tiếng Việt. Xác thực danh tính Odoo trước khi nhập mật



khẩu mới; submit kiểm session native còn hiệu lực, tạo user/password/mapping/



audit nguyên tử. Đặt lại cùng form, login chỉ đọc; không lưu password mới ở



transient/context/yêu cầu xác thực chờ/lịch sử. Giữ native hashing và policy.



Thay cách nhập qua change.password.wizard của CHG004, không thay policy quyền.







Yêu cầu trực tiếp HR-ACCOUNT-ROLE-001 cho phép triển khai/test/backup-restore/



áp main trong task này, ngoại lệ vai điều phối DEC-022; không commit/push.



Mỗi nhân viên dùng user riêng, không chọn/liên kết/gỡ user có sẵn. Thay phần



giao diện liên kết của DEC-038; giữ mapping hợp lệ, constraint user/company,



tài khoản hệ thống và lịch sử. Không tự cấp user cho toàn bộ roster.







Admin đúng company tạo user mới hoặc đổi staff ↔ HEAD KH-KD trong hồ sơ qua



preview/lý do/scope/audit nguyên tử, tái sử dụng tp.kd.department.role và guard



superuser hẹp. HEAD theo DEC-033/current matrix; chức vụ HR không cấp quyền.



Hạ role chặn nguồn quyền quản lý cấp riêng xung đột và giữ/liệt kê quyền riêng



hợp lệ. Phiên cũ bị thu hồi. Phòng khác chưa có bộ role thì báo chưa triển khai.



Tình trạng tài khoản là Mở/Khóa/Chưa có tài khoản, tách archive hồ sơ.







Giao diện native năm tab, sidebar navy/nội dung sáng, account & permissions rõ;



password theo Odoo native. Không mở thêm quy trình ký/hiệu lực/thanh toán, HR



toàn công ty cho HEAD hoặc hệ thống role mới. [Guide](demo/HR_ACCOUNT_ROLE_001_USER_GUIDE.md),



[security](security/HR_ACCOUNT_ROLE_001_SECURITY.md), [acceptance](demo/HR_ACCOUNT_ROLE_001_ACCEPTANCE.md).



Technical verification, visual/business acceptance và pilot authorization tách riêng.







## DEC-038 — HR native, roster mới, mã TP và xử lý tài khoản phù hợp (11/11/2026)







**Lệnh thực thi trực tiếp 11/11/2026 — CHG-20261111-002:** người dùng giao phiên



này thực hiện đầy đủ prompt, dùng đúng file nguồn, test `tp_tanphat_test`18079



trước, backup/restore kiểm chứng rồi áp `tp_tanphat_dev`18069; không commit/push.



Đây là ngoại lệ vai điều phối DEC-022 trong scope HR-001, không thay thẩm quyền



nghiệm thu nghiệp vụ/pilot hoặc cho phép payroll/tuyển dụng thiếu quy chế.



Kết quả thực tế xem status và [acceptance](demo/HR_001_ACCEPTANCE.md).







**Người dùng yêu cầu soạn kế hoạch/prompt:** dọn mẫu, đưa hồ sơ nhân viên cùng



phòng ban từ bảng công mới vào HR; mã số nguồn đổi thành mã TP (60 → TP10060),



chức năng HR thực, sidebar theo KH-KD và dashboard có biểu đồ tròn.







- Nguồn roster mới là `bang cham cong vao ra (1).xlsx`, hai sheet cùng 39 người/



  9 nhóm, không 78 người; metadata/hash và đối chiếu tại [kế hoạch HR](architecture/TP_HR_001_ROSTER_WORKSPACE_PLAN.md).



  Thay nguồn danh mục của DEC-034 cho lần nhập này, giữ lịch sử nguồn cũ.



- Mã nghiệp vụ TP+(10000+mã nguồn); không đổi PK/FK Odoo. Lưu mã nguồn riêng,



  kiểm unique, import idempotent; dùng model HR/version hiện hữu.



- Người dùng trả lời rõ: **“Liên kết hồ sơ nhân viên; giữ quyền KH-KD”**.



  Không cấp tất cả account KD quyền quản lý HR, không tự tạo 39 users. Chưa chỉ



  định người thật làm HR; main dùng admin, test actor giả cho kiểm quyền.



- Sau khi biết mapping alias còn mơ hồ, người dùng chỉ đạo lấy file mới làm



  chuẩn và **“có thể xóa những tài khoản hiện tại đi nếu thấy nó không phù hợp



  với file excel”**. Cách triển khai đề xuất là archive/disable account mẫu



  xác minh không phù hợp, có audit/backup và giữ admin/kỹ thuật. Mơ hồ danh



  tính để pending, không chuyển quyền sang người khác. Đây không phải lệnh



  hard-delete user/log/identity hoặc khóa account thật chưa đủ căn cứ.



- Phạm vi prompt gồm code/test/roster và rollout main 18069 sau backup/restore



  kiểm chứng, dùng test chuẩn 18079 theo DEC-037. Phiên soạn prompt chỉ đọc và



  viết tài liệu, chưa thực thi thay đổi ứng dụng/database/tài khoản.



- “Đầy đủ” lượt này là HR Foundation (hồ sơ/danh mục/import/quyền/UI/dashboard/



  Excel); chấm công/lương/nghỉ phép/tuyển dụng đầy đủ cần quy chế và đầu vào



  riêng. Không nhập giờ vào-ra hoặc bịa KPI từ workbook danh mục.







Chi tiết giao việc tại prompt HR-001 (`CLAUDE_HR_001_NATIVE_ROSTER_WORKSPACE.md`, đã lưu lịch sử Git).







## DEC-037 — Dọn dữ liệu mẫu và chuẩn hóa hai database local (10/11/2026)







**Yêu cầu trực tiếp và phạm vi đã xác nhận:** xóa dữ liệu nghiệp vụ mẫu; giữ



tài khoản, quyền và cấu hình. Giữ một database chính cùng một database test.







- Local dùng `tp_tanphat_dev`/18069 và `tp_tanphat_test`/18079 trên cluster



  workspace55432; giữ `postgres`, `template0`, `template1`. Không xóa bảng/schema



  Odoo, không thay service PostgreSQL khác hoặc source ứng dụng.



- Dọn đúng sample namespace/binding và phụ thuộc đã kiểm kê; giữ tài khoản,



  mật khẩu, nhóm/ACL/rule và HEAD role. Assignment/grant của dự án mẫu đi cùng



  dự án bị xóa; không coi đó là quyền toàn hệ thống phải cấp lại tự động.



- Backup database+filestore; diễn tập restore và dọn trên bản riêng, đối chiếu



  phần giữ lại và đăng nhập trước main. Bỏ database cũ theo danh sách chính xác



  sau khi kiểm bản lưu. Archive riêng tư không đưa Git.



- Test chuẩn tách filestore/session, tắt cron/SMTP và đổi UUID/URL. Tái sử dụng



  với một tác vụ ghi/migrate tại một thời điểm; không tiếp tục tạo DB theo task



  nếu chưa có yêu cầu riêng. Phát triển dữ liệu giả trên test trước; áp source/



  migration được giao lên main, không chép test đè main.



- Không reset sequence, đổi mật khẩu, nhập roster thật, gỡ module hoặc mở quyền



  xóa lịch sử trong ứng dụng. Danh mục/công ty và cấu hình Internal của Odoo



  giữ lại dù có tên DEV. Baseline HR12 mẫu trước đây chuyển thành lịch sử sau



  bảo trì; nguồn39người còn ngoài DB. Kết quả thật theo status và



  [runbook](../ops/runbooks/SAMPLE_DATA_CLEANUP_AND_TEST.md).







## DEC-036 — Thiết kế Home admin với 7 mục; nhân sự là chặng tiếp (10/11/2026)







**Yêu cầu trực tiếp:** chỉ hiển thị Kế hoạch Kinh doanh, Phòng Thiết kế,



Phòng Kỹ Thuật, Phòng BIM-QC, TADIC, Quản lý nhân sự và Tuyển dụng ở màn



admin; thiết kế trước, bước phát triển tiếp theo là module quản lý nhân sự.







- Thay phạm vi Home của DEC-035: đúng 7 mục, nhóm thành 5 phòng/đơn vị và



  2 chức năng nhân sự. KH-KD mở workspace hiện hữu; 4 đơn vị còn lại có trang



  Đang phát triển; HR/recruitment theo trạng thái module và quyền thực tế.



- Chỉ khung Home quản trị thay đổi. Người thường giữ Home/menu nghiệp vụ



  theo quyền hiện có; không suy HEAD KH-KD là quản trị hệ thống. Thiết kế đề



  xuất nhận diện admin bằng `base.group_system`; đây chưa phải thay đổi nhóm



  hoặc security runtime. Không cấp quyền HR từ việc thêm thẻ Home.



- Không đưa 4 nhóm còn lại lên khung này không có nghĩa xóa tổ chức hoặc



  nhân viên: nguồn DEC-034 vẫn 39 người/9 nhóm. Không tự import, tạo account,



  chuyển phòng hoặc sửa grant từ thay đổi điều hướng.



- Lượt hiện tại chỉ [thiết kế và preview](ui/UI_HOME_004_ADMIN_DESIGN.md),



  chuẩn bị prompt triển khai mới (`CLAUDE_UI_HOME_004_ADMIN_ONLY.md`, đã lưu lịch sử Git)



  và [kế hoạch HR-001](architecture/TP_HR_001_FOUNDATION_PLAN.md). Không sửa



  ứng dụng/DB/dev. Prompt Home cũ giữ lịch sử và được đánh dấu đã thay thế.



- HR phát triển tiếp từ hồ sơ nhân viên, tổ chức/chức danh và quyền; sau đó



  nhập roster có đối chiếu, báo cáo và tuyển dụng. Chấm công/nghỉ phép/lương



  cần quy tắc riêng; không coi nghiệp vụ HR toàn công ty đã được xác nhận.







## DEC-035 — Home đủ phòng/đơn vị và lối vào HR/Tuyển dụng (10/11/2026)







**Yêu cầu trực tiếp:** đưa các phòng lên Home, ngoài KH-KD khi bấm ghi “Đang



phát triển”, thiết kế gọn/đẹp, thêm Quản lý nhân sự và Tuyển dụng.







- Bổ sung phạm vi khung Home ở DEC-031: theo 9 nhóm nguồn mới DEC-034,



  1 workspace KH-KD hiện hữu, 8 landing placeholder riêng. Không thêm HĐQT từ



  bảng cũ hoặc tạo hai workspace KH-KD/Ban Kinh Doanh trùng nhau.



- Hai thẻ Quản lý nhân sự/Tuyển dụng là chức năng dùng chung, không phải hai



  phòng mới. Prompt quy định mở module native đã cài/có quyền; thiếu quyền khác



  chưa triển khai. Không suy HEAD có quyền HR hoặc tự cài/cấp nhóm HR trong batch Home.



- Chỉ thêm khung và lối vào; ưu tiên nghiệp vụ KH-KD, không triển khai đầy đủ



  phòng khác hoặc nhập nhân viên thật. Giữ DEC-029/030/033 và vai trò điều phối.



- UI-HOME-004 (`CLAUDE_UI_HOME_004_DEPARTMENTS_HR_RECRUITMENT.md`, đã lưu lịch sử Git) giao



  clone-test/ảnh trước–sau, backup/restore verified rồi áp18069. Soạn prompt



  không phải đã sửa giao diện, cài module hoặc nghiệm thu chức năng HR.







## DEC-034 — Dùng bảng nhân sự tuần 1 tháng 11 làm nguồn hiện hành (10/11/2026)







Người dùng cung cấp `202611_tanphat_chamcong_tuan1.xlsx`, rồi xác nhận



**“cứ làm theo file tôi mới gửi đi”** khi được hỏi về khác biệt với phân công cũ.







- Dùng danh sách/phòng/chức vụ trong nguồn mới cho hồ sơ kiến thức và kế hoạch;



  giữ tài liệu cũ làm lịch sử, không lấy nhiệm vụ cũ ghi đè nhóm trong file mới.



- Kiểm được 39 dòng/9 nhóm, mã không trùng, tên/mã/chức vụ đối chiếu XML; kỳ



  02–07/11/2026, hash và locator ở [baseline](architecture/TP_STAFF_SOURCE_BASELINE.md).



- Tên/mã nhân viên trích xuất lưu ngoài Git; bảng công không tự là sơ đồ quản



  lý, danh mục tài khoản, căn cứ thẩm quyền duyệt hoặc tình trạng lao động.



  Không tự mapping sang user/grant, chuyển phòng hay import vào DB.







## DEC-033 — HEAD toàn quyền nghiệp vụ KH-KD (10/11/2026)







**Yêu cầu trực tiếp:** “viết prompt cho tôi thùy anh (trưởng phòng) sẽ toàn quyền



trong phòng kinh doanh”. Người dùng đã chốt hướng phân quyền HEAD; việc cấp



quyền thực tế chưa thực hiện trong lượt soạn prompt này.







- Thay hướng HEAD chỉ đọc/rà soát và giới hạn vài dự án preset bằng quyền quản



  lý toàn nghiệp vụ KH-KD, kể cả hồ sơ nhân viên khác và dự án mới thuộc phòng.



  Chi tiết triển khai/test tại KD-HEAD-001 (`CLAUDE_KD_HEAD_001_DEPARTMENT_FULL_CONTROL.md`, đã lưu lịch sử Git).



- Diễn giải triển khai: đầy đủ lập/sửa nháp, gửi/gửi lại, rà soát/trả lại hồ sơ



  người khác, phân công, Project/WBS, đọc/sửa tiền nháp và file/báo cáo/XLSX trong



  đúng company/department. Không hardcode tên hoặc scope hữu hạn của seed cũ.



- Toàn quyền nghiệp vụ vẫn theo state/phiên bản/audit và self-review hiện hành;



  không sửa/xóa lịch sử hoặc tự suy thẩm quyền BASE/ký/hiệu lực/kế toán/thực chi.



  Không đồng nghĩa admin hệ thống, quyền đọc mọi phòng hoặc cấp grant bảo mật



  cho người khác. Chưa xác nhận hạn mức ký hoặc quy chế bốn mắt toàn công ty.



- Đây là delta HEAD cụ thể, không duyệt toàn bộ V2 hoặc thay quyền bốn actor



  còn lại. Prompt giao clone-test/backup/restore verified rồi áp HEAD dev18069;



  không phải tuyên bố đã áp, đã kiểm runtime quyền hoặc đã nghiệm thu/pilot.







## DEC-032 — Tách Quản lý dự án và Quản trị dự án trong KH-KD (09/11/2026)







**Người dùng yêu cầu trực tiếp:** “tách riêng 2 cái quản lý và quản trị dự án đó ra”



và viết prompt triển khai, hoàn thiện các mục đã bàn với lãnh đạo.







- Hai khu vực điều hướng/action/góc nhìn riêng trong workspace KH-KD:



  Quản lý dự án tập trung WBS, công việc, tiến độ, phân công và đầu ra;



  Quản trị dự án tập trung hồ sơ thương mại/hợp đồng, khoán, sản lượng,



  nghiệm thu, đề nghị thanh toán và nghĩa vụ. Cùng hồ sơ gốc/project ID,



  không nhân bản dữ liệu hoặc database theo hai tên gọi.



- Scope prompt gồm chín ý và hai làm rõ tại



  phân tích cuộc họp (`architecture/TP_KD_MEETING_REFINEMENT_20261109.md`, đã lưu lịch sử Git trước `KD-PRUNE-001`):



  Người phụ trách đứng trước hạn, đối tác nhiều loại có vai trò; thêm Dự án/



  Chủ đầu tư/tình trạng-nhật ký/giá gói/Đấu thầu đúng quan hệ nghiệp vụ.



- Xác nhận này là yêu cầu tách chức năng và giao chuẩn bị prompt thực thi,



  không phải hoàn tất code, duyệt mọi dòng KD-ROLE-V2, mở TASK-001 cho người



  thật hoặc thay thẩm quyền BASE/ký/hiệu lực/kế toán. Các trạng thái/field/



  capability chi tiết trong prompt là baseline triển khai/test, không tự



  trở thành quy chế pháp lý đã được công ty phê duyệt.



- Giữ DEC-030/031 và vai trò điều phối. Phiên này chỉ viết



  prompt KD-PROJECT-RESTRUCTURE-001 (`CLAUDE_KD_PROJECT_RESTRUCTURE_001.md`, đã lưu lịch sử Git),



  chưa chạy hoặc áp ứng dụng. Mục tiêu dev18069 qua test/audit/backup/restore;



  correction F1–F3 và quyền người thật chưa duyệt giữ cổng tương ứng.







## DEC-031 — Trang chủ theo workspace, ưu tiên hoàn thành KH-KD (07/11/2026)







**Đã xác nhận trực tiếp bởi người dùng:** đồng ý gom nghiệp vụ theo workspace, rồi làm rõ: “những phòng ban khác không quan trọng đâu bây giờ tôi muốn setup sẵn giao diện trang chủ cho logic trước thoi còn nghiẹp vụ và chức năng các thứ thì phạm vi hiện tại đang làm cho phòng kinh doanh, cứ hoàn thành phòng kinh doanh trước đã”.







- Trang chủ ưu tiên **Kế hoạch Kinh doanh** và công cụ cá nhân theo quyền; bỏ lưới “Ứng dụng nghiệp vụ” khỏi nội dung chính cho nhân viên. Chức năng KH-KD truy cập trong workspace, cùng model/action/dữ liệu hiện có.



- Quản trị hệ thống có “Tất cả ứng dụng” và thiết lập theo quyền. Người thường vẫn giữ đường native tới công cụ khác đã được cấp; không thu hồi/mở quyền vì ẩn lưới.



- Hiện không dựng workspace/nghiệp vụ các phòng khác hoặc thẻ giả. Hoàn thành KH-KD trước; catalog có thể mở rộng sau, không nhân bản dữ liệu theo phòng.



- Giữ DEC-023/029/030, session/Home Action, dữ liệu/quyền/workflow và gate nghiệp vụ/pilot. [Danh sách tổ chức nguồn](architecture/TP_ORGANIZATION_SOURCE_BASELINE.md) không phải lệnh tạo cây phòng ban hoặc đổi tên Ban Kinh Doanh.







Prompt UI-HOME-003 (`CLAUDE_UI_HOME_003_KD_FIRST.md`, đã lưu lịch sử Git) là bước thực thi tiếp theo; CHG-20261107-005 chỉ chuẩn bị tài liệu, chưa sửa application/runtime.







## KD-NATIVE-001 — Giữ254, thiếu6phụ lục (06/11/2026)







Người dùng trả lời trực tiếp: “Giữ254, ghi rõ thiếu6phụ lục”. Action audited `create_amendment` cần không còn revision đang xử lý; task chưa cho mở `review_complete`. Quyết định này thay mục tiêu260 tại7A/CHG006 cho kết quả bàn giao task:254bản ghi nghiệp vụ,10hợp đồng/0phụ lục, các nhóm khác giữ cơ cấu. Không mở gate pháp lý hoặc tạo model dự kiến phụ lục để bù. Prompt260giữ lịch sử, bàn giao ghi rõ chênh6.







## KD-NATIVE-001 — Quyền thực thi và trình diễn dev (06/11/2026)







Người dùng trực tiếp giao phiên chính thực hiện toàn `deliverables/PROMPT_KHKD_NATIVE_18069.md`, bổ sung7A–7C/CHG006, tuần tự các lô, clone-test rồi tích hợp dev18069 sau backup/restore. Ngoại lệ DEC-022 chỉ KD-NATIVE-001; cho custom addon/model/native UI và dataset tổng hợp bền260 mục tiêu, không commit/push hoặc cleanup dữ liệu mới trên dev. Không hỏi lại quyền tích hợp đã cho. Đây không là business acceptance/pilot hoặc cấp grant người thật; Q2/TASK-001/pháp lý/BASE/ký/hiệu lực/hạch toán/tiền thật giữ nguyên. Chỉ ghi số thực sau khi seed/verify dev, không coi mục tiêu là số đã tạo.







## DEC-030 — Giao diện chính phát triển trong Odoo (05/11/2026)







**Đã xác nhận trực tiếp bởi người dùng:** “tôi quyết định sẽ phát triển fe dựa trên odoo chứ ko tác riêng fe ra nữa”. Giao diện chính TANPHAT ONE dùng native Odoo, view/action chuẩn và OWL/QWeb/SCSS trong `custom_addons/` khi cần. DEC-030 thay lựa chọn frontend độc lập trong DEC-001 và định hướng login React chính ở DEC-012; giữ backend Odoo, dữ liệu, session, API và các kết quả đã có. Đây là quyết định hướng phát triển, chưa tự chuyển route/login hoặc triển khai UI còn thiếu.







- Giữ nguyên DEC-002/003/013/014/017/023/029: một database mỗi môi trường, không sửa core, BASE duyệt chính thức giai đoạn đầu, quyền tiền và workspace theo scope; TADIC/TACICO cùng công ty.



- Source React, OpenAPI, API và test lịch sử được bảo toàn; không xóa/gỡ/ngừng dịch vụ hoặc rewrite workflow chỉ vì đổi hướng. Chuyển từng luồng sang native phải có task, test và kiểm hồi quy riêng.



- Native Odoo được dùng ORM/RPC theo cơ chế chuẩn; action/model backend tiếp tục enforce state/capability/company/project/financial scope. Không bypass bằng direct state write, sudo hoặc chỉ ẩn nút.



- TP Contracts chưa có UI native đầy đủ. Backend draft/submit/return/rework đã có; cần đặc tả rồi triển khai menu/list/form/action native tái sử dụng đúng backend, không code lại nghiệp vụ. Quyết định này không xác nhận hạn mức, cấp quyền người thật hoặc mở pilot.







Xem [hướng hiện hành và phần cần chuyển](architecture/TP_NATIVE_ODOO_DIRECTION.md). Lượt CHG-20261105-001 chỉ cập nhật hướng dẫn/tài liệu; chưa sửa application code hoặc runtime.







## DEC-029 — TADIC và TACICO là đơn vị nội bộ cùng công ty (04/11/2026)







**Đã xác nhận trực tiếp bởi người dùng:** TADIC và TACICO là đơn vị nội bộ cùng công ty, không phải hai pháp nhân riêng. Không tạo `res.company`, database, bộ khách hàng hoặc dự án trùng chỉ để phân biệt hai đơn vị này. Giữ một database cho mỗi môi trường theo DEC-002 và workspace theo quyền theo DEC-023.







**Hệ quả thiết kế:** tổ chức hai đơn vị dưới cùng công ty; ánh xạ vào cây phòng ban/đơn vị hiện có sau khi xác định cấp trên và mã đơn vị. Phân công dự án và quyền dữ liệu được kiểm tra ở backend; cùng công ty không đồng nghĩa tự được xem tiền, hồ sơ nhân sự hoặc dự án của đơn vị khác. Chưa xác nhận đơn vị cha, người quản lý, quyền duyệt hoặc mô hình phân bổ chi phí; không suy ra những quyền này từ tên đơn vị.







Lượt xác nhận chỉ cập nhật tài liệu. Không tạo đơn vị/tài khoản, đổi schema, seed dữ liệu thật hoặc điều chỉnh quyền trên runtime. Xem [thiết kế database](architecture/TP_DATABASE_DESIGN.md#1-phương-án-chọn).







## DASH-UI-001 — Thực thi riêng dashboard native (04/11/2026)







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-028 | Người dùng giao trực tiếp task và cho triển khai/kiểm thử/handoff; áp dụng CHG-20261104-001 | Phiên chính được sửa đúng dashboard UI/reporting native18069 sau snapshot/clone. Ưu tiên native; OWL/SCSS/backend report giới hạn addon custom và hai binding được giao khi native spreadsheet thiếu phép phân bổ/filter đúng. | Ngoại lệ chỉ DASH-UI-001; DEC-022 mặc định giữ nguyên. Không đổi workflow/quyền/allowlist/chứng từ/password, core/React/prototype, commit/push hay dựng demo cũ. Dữ liệu hiện tại thắng mốc lịch sử khi có tracking bằng chứng. Technical verification không thay audit độc lập/business/pilot. [Runbook](demo/dashboards/README.md). |







## DEC-022 — Phiên chính điều phối, Claude triển khai







**Ngoại lệ trực tiếp 06/11/2026, CHG-20261106-002:** người dùng giao phiên chính chạy nốt `CLAUDE_UI_CTR_NATIVE_001A.md` vì Claude hết token. Cho thực thi UI001a trên DB test với fixture, acceptance trước implementation; không áp dev, không commit/push. Ngoại lệ này không đổi policy nghiệp vụ hoặc vai trò điều phối mặc định ở task khác.







**Trạng thái:** người dùng xác nhận trực tiếp ngày 28/10/2026. Phiên chính lập kế hoạch, tổng hợp nội dung/ý tưởng, phân tích, kiểm source/test lại kết quả Claude và phát prompt; không trực tiếp sửa application code trong vai trò này. Claude triển khai từng batch được giao, chạy test và cập nhật handoff. Phiên chính audit độc lập, đưa finding/correction hoặc next prompt; technical acceptance không thay xác nhận nghiệp vụ/pilot. Đây là phương thức làm việc, không phải quyết định mở thêm chức năng hoặc phê chuẩn toàn bộ roadmap. Người dùng có thể đổi vai trò/phạm vi bằng chỉ thị trực tiếp. Xem [quy trình điều phối](AI_COORDINATION_WORKFLOW.md).







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-001 | Hướng frontend đã được DEC-030 thay thế ngày 05/11/2026 | Lịch sử: web riêng gọi API Odoo; backend modular monolith giữ nguyên | Giao diện chính hiện là native Odoo; không xóa source/API cũ |



| DEC-002 | Đã áp dụng ở dev | Một PostgreSQL database cho mỗi môi trường, dùng chung các phòng | Dùng ORM chuẩn, company/project/assignment scope; staging/production chưa được dựng |



| DEC-003 | Đã áp dụng | Kế thừa model chuẩn và giữ custom code trong `custom_addons/` | Không sửa core và không nhân bản users/partners/departments/projects |



| DEC-004 | Đã xác nhận | Root `C:\TANPHAT ONE`, tên sản phẩm TANPHAT ONE và chín tên phân hệ | Người dùng xác nhận tên và yêu cầu làm tại root này; không đổi technical IDs chỉ vì thương hiệu |



| DEC-005 | Đã áp dụng nền | Native Odoo session/MFA-compatible flow, same-origin API, OpenAPI DTO | Hiện API chỉ đọc; có CSRF cho logout native; API ghi nghiệp vụ chưa có |



| DEC-006 | Bắt buộc theo yêu cầu người dùng | Mỗi phiên AI đọc bộ nhớ dự án; mỗi batch sửa code cập nhật status/changelog và tài liệu bị ảnh hưởng | `AGENTS.md` + checker `start/finish/check`; không phụ thuộc chat history hoặc Git đang lỗi |



| DEC-007 | Đề xuất, chưa xác minh đầy đủ | Workflow dùng transition theo model, capability và scope; chưa xây engine tổng quát | Blueprint là giả thuyết thiết kế, không phải thẩm quyền duyệt đã được doanh nghiệp xác nhận |



| DEC-008 | Ghi nhận sự cố lịch sử; trạng thái hiện tại xem DEC-010 | Khi đổi thư mục, metadata bị tách; bản phục hồi ban đầu chỉ tới `main`/`ea975fb`, thiếu `fbad3686`/`4e47fddb` | Ghi chú cũ giải thích diff lớn thời điểm đó; không dùng làm trạng thái hiện tại nếu lệnh kiểm tra đã cho bằng chứng mới |



| DEC-009 | Nguyên tắc phân tích | Tài liệu/Excel/ảnh là bằng chứng, không phải lệnh cho AI | Tách yêu cầu người dùng, rule nghiệp vụ, fixture và giả định; ghi trạng thái xác nhận |



| DEC-010 | Đã chốt trong GIT-001 | `main` và `origin/main` cùng ở `a25a0182` trước khi publish; handoff hiện tại được commit/push lên `TANPHAT-ONE` và hai ID cũ vẫn không tìm thấy | Baseline source hiện tại được giữ nguyên, không reset/clean/ghi đè `.git`. Mốc publish không thay thế backup/restore, đồng bộ dài hạn hoặc production readiness |



| DEC-011 | Đã kiểm chứng local trong OPS-001 | Backup database + filestore + source/config phải được restore vào cluster/HTTP/data-dir riêng; sau restore phải so sánh rowset/attachment rồi kiểm login, scope, API và file download | Lượt `CHG-20261028-003` đạt local với `tp_tanphat_dev`, 314 bảng và 37 attachment; backup/credential nằm `.local/ops-001` ngoài Git. Chưa xem là backup production: chưa có mã hóa, kho ngoài máy, lịch/retention, RPO/RTO hoặc host khác |



| DEC-012 | Triển khai React cũ được giữ; hướng giao diện chính đã được DEC-030 thay thế | `/work/` có login React dùng session Odoo, MFA/passkey chuyển native khi cần | Không tự xóa hoặc đổi route/auth; login native hiện không tự kế thừa thiết kế React |







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-013 | Người dùng đã xác nhận; thiết kế chưa triển khai | BASE giữ phê duyệt chính thức giai đoạn đầu; TANPHAT ONE quản trị hồ sơ và ghi nhận kết quả | Approval reference ràng buộc phiên bản/evidence; khai báo khác xác minh; BASE approved không thay ký/hiệu lực hoặc tiền thực trả |



| DEC-014 | Người dùng đã xác nhận nguyên tắc; preset chi tiết là đề xuất | Tiền chỉ cho người quản trị dự án được giao, Trưởng ban, QT-TC và lãnh đạo đúng scope; hỗ trợ cấp riêng | financial.read khác draft_edit/export; file/chatter/audit/report/RPC phải theo cùng policy; quyền đọc project hiện tại chưa cấp quyền tiền |



| DEC-015 | Ghi nhận chưa biết; cổng bắt buộc cho action liên quan | Không đặt hạn mức ký/duyệt hoặc tự suy thẩm quyền từ chức danh; bốn mắt chưa xác nhận | Q1–Q3 của BIZ-001 chặn xác minh/chốt pháp lý/pilot liên quan, không chặn read schema hoặc draft development độc lập trên test |



| DEC-016 | Quy tắc mẫu đã đối chiếu; snapshot domain là đề xuất | Giá cập nhật PKH là tổng mới theo phạm vi, không phải delta; các sự kiện sản lượng/nghiệm thu/hóa đơn/tiền tách nhau; cấp 2 không cộng tổng lần hai | Snapshot revision đầy đủ dựng từ bản trước/phụ lục có provenance; không copy điều kiện giá dương cuối/ID toàn cục hoặc bảng transaction đa năng; hồ sơ pháp lý/thuế/hồi tố còn cần xác nhận |



| DEC-017 | Đã áp dụng ở dev trong CTR-001 | `financial_read` là `tp.project.grant` theo user + project (lý do, thời hạn, thu hồi); số tiền nằm ở model riêng (`tp.contract.line.amount`, `tp.approval.reference.amount`) có access domain theo grant; tài liệu phân loại `general`/`financial`. Grant chỉ superuser cấp khi Q2 chưa chốt; Platform Manager/admin không có tiền mặc định; API đọc đặt trong `tp_planning_api` | Field group toàn cục không giới hạn được theo từng project; model riêng làm ORM read/search/`read_group`/export, RPC, API và tệp cùng bị chặn. Không suy grant từ chức danh khi chưa có văn bản phân công; admin/superuser vẫn có khả năng truy cập kỹ thuật |







DEC-013–017 cụ thể hóa baseline ở DEC-007 và thay phần chưa chốt về lựa chọn nơi duyệt/cách hiểu giá trong mẫu. Văn bản thẩm quyền, bốn mắt, điều khoản giữ lại/thuế/ngày hiệu lực và chính sách correction sau chốt vẫn chưa được coi là xác nhận chỉ từ blueprint hoặc fixture. Xem BIZ-001 (`architecture/TP_KD_WORKFLOW_AND_PERMISSIONS.md`, đã lưu lịch sử Git trước `KD-PRUNE-001`).







## DEC-023 — Một nền giao diện chung, workspace theo phòng ban và quyền







**Nguyên văn người dùng đã chốt:** “Một nền giao diện chung cho toàn hệ thống, nhưng mỗi phòng ban có workspace, menu, dashboard, trường dữ liệu và nút thao tác khác nhau theo vai trò và quyền.”







**Trạng thái:** người dùng xác nhận trực tiếp ngày 29/10/2026 nguyên tắc dùng một nền giao diện chung cho toàn hệ thống, còn trải nghiệm thay đổi theo phòng ban/vai trò/quyền. TANPHAT ONE không tạo một frontend lặp lại cho từng phòng ban; cũng không coi việc ẩn nút trên frontend là biện pháp bảo mật. Các cơ chế technical dưới đây là khung đề xuất để đặc tả dần, không phải danh mục menu, route, field hoặc capability đã được công ty phê duyệt.







| Quy tắc | Áp dụng |



| --- | --- |



| Common shell | **Nguyên tắc đã chốt:** một nền giao diện chung. Thành phần như thương hiệu, tìm kiếm, thông báo, tài khoản là thiết kế UX đề xuất. |



| Department workspace | **Nguyên tắc đã chốt:** mỗi phòng/vai trò có trải nghiệm khác nhau. Danh sách workspace, navigation, KPI và quick action cụ thể cần domain owner/spec riêng. |



| Shared detail | **Đề xuất kỹ thuật:** tái sử dụng bản ghi canonical khi một hồ sơ được nhiều phòng cùng xử lý; route, section và field cụ thể còn phải đặc tả theo domain. |



| Backend authority | **Nguyên tắc kiến trúc:** quyền phải được enforce ở backend theo các quyết định security hiện hành. DTO/`allowed_actions` là cách triển khai đề xuất, chưa mở thêm capability. |



| User context | **Đề xuất kỹ thuật:** một người có thể có nhiều assignment/workspace; không thay thế kiểm tra quyền trên từng record. |







**Cơ sở/ảnh hưởng:** mô hình này phù hợp với cách tổ chức role-based workspace phổ biến trong Odoo, SAP Fiori, Dynamics 365 và Salesforce, đồng thời phù hợp các quan sát đã ghi về Base/IMIS2. Đây là quyết định UX/kiến trúc của TANPHAT ONE; các menu, field, dashboard và capability cụ thể của từng phòng vẫn phải có đặc tả/owner riêng. Các route frontend dùng một app; addon backend tiếp tục chia theo nghiệp vụ và nguồn dữ liệu, không chia theo phòng ban.







## DEC-024 — Demo native Odoo toàn hệ thống cho lãnh đạo







**Trạng thái:** người dùng xác nhận trực tiếp ngày 30/10/2026 hai lựa chọn: “Dựng native Odoo để demo trước” và “Dựng khung toàn hệ thống”. Phiên chính tiếp tục điều phối và viết prompt; Claude triển khai.







**Phạm vi đã cho phép:** khung trình diễn bằng Odoo native trên môi trường riêng, dữ liệu giả; tận dụng module/model sẵn có, bổ sung common workspace/dashboard/menu và màn hình minh họa có nhãn cho phần chưa triển khai. Giữ chín tên phân hệ hiện hành; CRM/Request/Bid được giới thiệu như mục bổ sung, không tự trở thành nghiệp vụ đã nghiệm thu. Cho phép fixture actor/grant theo policy hiện có trong DB demo, không cấp quyền người thật.







**Ranh giới:** đây là bản trình diễn ưu tiên trước, không thay DEC-001/023 về frontend React + API Odoo hoặc DEC-013/017 về BASE/quyền tiền. Không mở production/pilot, không nâng cấp DB dev/test, không tự nghiệm thu AUTH-002 còn pending. Chức năng dự kiến và chức năng runtime phải phân biệt trên UI/tài liệu. Prompt tại UI-DEMO-001 (`CLAUDE_UI001_NATIVE_ODOO_DEMO.md`, đã lưu lịch sử Git); việc viết prompt không chứng minh đã có demo chạy được.







## BIZ-002 — Ưu tiên thiết kế nghiệp vụ trước code (28/10/2026)







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-018 | Người dùng xác nhận phạm vi và thứ tự | Lượt BIZ-002 chỉ phân tích/viết tài liệu toàn công ty A–M, bắt đầu chi tiết từ KD; hoàn thiện quy trình, dữ liệu, quyền, quy tắc và nghiệm thu trước code. Người dùng quyết định chuyển giai đoạn | Thay ưu tiên Next action hướng CTR-002 của CHG-008; giữ nguyên CTR-001 đã bàn giao/read runtime. Không sửa source/schema, setup/upgrade/seed/credential, commit/push hoặc tự nhắn chat khác |



| DEC-019 | Nguyên tắc thiết kế đã yêu cầu; chi tiết là đề xuất | Một nguồn sự thật theo phần: workflow KD giữ mapping contract/Q1–Q8, BIZ-002 mở rộng A–M/RACI/dictionary/tích hợp/KPI/scenario/readiness; phân biệt U quyết định người dùng, O quan sát nguồn, D thiết kế, Q chưa đủ căn cứ, R runtime | [Bộ thiết kế BIZ-002](architecture/TP_BIZ002_DESIGN_PACKAGE.md); Q9–Q14 bổ sung theo domain. Không coi source Excel/ảnh, walkthrough hoặc checker là quy chế được công ty duyệt; không ledger/workflow engine song song |







RACI/capability/transition mới, policy field/export/attachment, SLA/threshold/retention và mô hình tích hợp chỉ trở thành quy tắc được áp dụng sau cổng theo [readiness](architecture/TP_BIZ002_ACCEPTANCE_AND_READINESS.md); chưa có quyết định nào đóng Q1–Q14 trong lượt tài liệu này. DEC-013–017 tiếp tục hiệu lực trong phạm vi đã ghi.







## CTR-002a — Mở code draft/submit/return chỉ trên test (28/10/2026)







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-020 | Người dùng xác nhận 28/10/2026 | Cho phép chuyển CTR-002a-P1 sang code chỉ trên database test với dữ liệu giả và actor fixture, dù Q2 còn mở: draft/sửa draft, submit → `in_review`, trả lại có lý do → `returned`, sửa và submit lại. Q2 vẫn chặn người dùng thật/pilot | Capability CTR-002a là grant theo project + phòng ban do superuser/fixture tạo; không cấp cho user thật, không suy từ chức danh. Ngoài phạm vi: BASE approved/verified, chữ ký/thẩm quyền ký, effectivity, nghiệm thu/thanh toán/giao khoán, cancel revision, quản trị grant người dùng thật |



| DEC-021 | Người dùng giao AI quyết định cho CTR-002a-P1 ngày 28/10/2026; giới hạn ở test/thiết kế | Người lập KD có assignment được draft/edit/submit; commercial reviewer phải khác người gửi của từng submission; vì vòng review có kiểm tra số tiền nên sender/reviewer cần `financial_read`; sửa tiền thêm `financial_draft_edit`. Không suy quyền từ chức danh; không mở legal/BASE/payment/grant người thật | Đây là chính sách kỹ thuật/nghiệp vụ giới hạn cho test fixture, không phải quy tắc bốn mắt toàn công ty, không bổ nhiệm Q2-A/Q2-B hoặc thẩm quyền ký; backend phải enforce self-review và UI loại người gửi |







## VI-002 — Một bộ nhãn tiếng Việt cho `tp_contract` (02/11/2026)







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-025 | Người dùng xác nhận 02/11/2026 (“Use new catalog”) | Nhãn selection của `tp_contract` lấy theo `custom_addons/tp_contract/i18n/vi.po` (VI-001). Catalog của `tp_demo_workspace` dùng cùng bản dịch theo từng XML ID, và chuỗi cứng của demo cũng đổi theo. | Đóng G9 trong source, không đổi state key, XML ID, domain hay dữ liệu. Runtime demo18109 chưa nâng cấp. Nhãn React contracts (G10): người dùng chọn giữ nguyên ngày 02/11/2026 (“Leave React as is”), nên React và Odoo tạm hiện hai cách viết. |







## NATIVE-DATA-003 — Yêu cầu prompt dữ liệu mẫu liên thông (02/11/2026)







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-026 | Người dùng yêu cầu soạn prompt, chưa thực thi | Chuẩn bị bộ dữ liệu mẫu hiện có trên dev 18069 thành tình huống vận hành liên thông theo người dùng/dự án/chứng từ; tái sử dụng ID, giữ nguồn gốc giả lập, chứng minh bằng actor/action/quyền và dữ liệu nguồn. Prompt NATIVE-DATA-003 (`CLAUDE_NATIVE_DATA003_CONNECTED_OPERATIONS.md`, đã lưu lịch sử Git) mô tả phạm vi để giao Claude sau. | Không coi đây là nghiệm thu hoặc lệnh chạy migrator ở phiên viết prompt. Phạm vi đề xuất khi giao thực thi gồm actor giả/login, linkage và native action an toàn; policy managed-task/TP workflow và posting/thu chi dev cần batch riêng, không tự mở người dùng thật/pilot hoặc phục hồi demo cũ. |







## NATIVE-DATA-003 — Chuyển vai trò thực thi giới hạn (02/11/2026)







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-027 | Người dùng xác nhận trực tiếp “Chuyển vai trò: thực thi trong phiên này”; đã áp dụng phần an toàn CHG-014 | Cho phiên chính triển khai đúng prompt NATIVE-DATA-003 ở dev18069 sau snapshot/clone. Cho bật login actor giả, hierarchy/linkage, bridge CRM→Project và correction security B3 có spec/test riêng; native submit/approve chỉ khi không posting/payment hoặc gửi ra ngoài. | Ngoại lệ vai trò chỉ task này, không thay DEC-022 mặc định hay DEC-001/013/017/020/021. Ba addon bridge/timesheet scope/dashboard privacy đã clone-test rồi cài dev. Không mở generic managed-task write, TP workflow/grant hoặc hạch toán/thu chi dev. Kết quả `PARTIAL_WITH_GAPS`, [TASK-001](architecture/RFC_TASK_001_MANAGED_TASK_PROGRESS.md) chờ policy; [runbook/evidence](demo/NATIVE_DATA_003_CONNECTED_OPERATIONS.md). Technical audit/business/pilot vẫn riêng, không suy ra từ chuyển vai trò. |











## HR-DASH-001 — Thực thi dashboard và khóa tài khoản (11/11/2026)







| ID | Trạng thái | Quyết định | Cơ sở/ảnh hưởng |



| --- | --- | --- | --- |



| DEC-039 | Người dùng yêu cầu trực tiếp; đã triển khai CHG-20261111-010 | Phiên chính thực thi prompt HR-DASH-001 trong scope này; kiểm18079, backup/restore kiểm chứng, áp18069, không commit/push. Bổ sung khóa/mở, cột Tình trạng Khóa/Mở/Chưa liên kết; thông báo đăng nhập bị khóa và Gửi phản hồi placeholder. | Giữ native Odoo; khóa user tách archive employee. Admin đúng company nhập lý do, bảo vệ tài khoản hệ thống/self; nativeactive + cờHR/tokenrevision, session cũ không hồi sinh. Chỉ thông báo khóa sau credential đúng; feedback chưa gửi backend. Không sửa roster/quyền/password người thật để test. Ngoại lệ vai trò chỉ task, visual/business/pilot riêng; xem guide HR-DASH-001. |

## Chấm công ưu tiên tệp mới — DEC-059 (19/11/2026)

Người dùng yêu cầu trực tiếp bỏ mục Bảng chấm công cũ, mở bảng Vào/Ra mặc định;
sau đó chốt bỏ “Trùng/Khác giờ”, dữ liệu cập nhật theo tệp tải lên mới nhất.
Quyết định này thay phần DEC-058 yêu cầu chọn nguồn thủ công trước tổng hợp.
Tệp vẫn lưu riêng bất biến để tra cứu. Thứ tự upload server (ID dưới company
advisory lock), nhiều tệp trong một lần thì tệp cuối ưu tiên. Phạm vi thay thế
là employee/day có trong tệp: blank cũng thay giờ import trước thành chưa ghi
nhận, không suy nghỉ; không xóa dữ liệu người/ngày ngoài tệp. Không thay kỳ đã
chốt, điều chỉnh đã duyệt hoặc sự kiện API. Không tự ghép mã/tên không chắc chắn
hoặc giờ sai; hiển thị cần kiểm tra. Nguồn cũ không tự thắng khi áp lại. Giữ
backend import capability, không cấp raw source cho toàn bộ nhân viên. Số muộn
theo kỳ Excel, không tự chia ngày. Không tự phát lại nguồn thật cũ trong deploy.
