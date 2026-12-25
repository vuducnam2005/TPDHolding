# NAV-GROUPS-001 / NAV-GROUPS-003 — Quy hoạch danh mục ứng dụng và sidebar TPD Holding

Cập nhật: 08/12/2026 · Quyết định: `DEC-086`, `DEC-088` (`BRAND-TPD-001` & `NAV-GROUPS-003`, nhánh `dev`)

Thay đổi chỉ chạm **điều hướng** và **thương hiệu hiển thị (`TPD Holding`)**: không đổi model, ACL, record rule, workflow hay dữ liệu.
XML ID, action, model và URL cũ giữ nguyên; các route cũ của Planning được giữ alias sang 2 mục mới. Mọi quyền vẫn kiểm ở backend.

## 1. Năm ứng dụng trên Trang chủ (`DEC-088`)

| # | Ứng dụng | Kiểu | Màu | Mở tới |
| --- | --- | --- | --- | --- |
| 1 | Nhân sự và Hành chính | nhóm | xanh ngọc (teal) | `/app/ung-dung/nhan-su-hanh-chinh` |
| 2 | Văn phòng số | nhóm | xanh dương | `/app/ung-dung/van-phong-so` |
| 3 | Lập KH và Báo cáo (tooltip “Lập kế hoạch và Báo cáo”) | nhóm | tím | `/app/ung-dung/lap-ke-hoach-bao-cao` |
| 4 | Việc cá nhân | ứng dụng riêng | xanh lá | `project_todo.menu_todo_todos` |
| 5 | Kho thiết bị | ứng dụng riêng | nâu | `tp_equipment.menu_root` |

- **Tất cả ứng dụng** là nút phụ ở đầu khung “Ứng dụng”, không phải ô thứ 6.
- Đã gỡ bỏ hoàn toàn mục **Hội đồng quản trị** (khỏi Trang chủ, catalog, App Switcher, tìm kiếm, action `action_nav_board*` và URL `/app/ung-dung/hoi-dong-quan-tri*`) và bỏ dòng giới thiệu phụ trên banner Trang chủ.
- Ô chỉ hiện khi người dùng thấy ít nhất một mục bên trong.
- Bố cục lưới cân bằng không ô trống: desktop (`>=1025px`) 3 trên + 2 dưới (`repeat(6)` span 2 / span 3), tablet/mobile (`381–1024px`) 2+2+1 (ô thứ 5 chiếm full width), narrow mobile (`<=380px`) 1 cột.

## 2. Sơ đồ điều hướng

```text
Trang chủ (logo → Trang chủ)
├── Nhân sự và Hành chính ─ sidebar nhóm (accordion)
│   ├── Nhân sự ............ tp_hr_workspace.menu_hr (nhân viên, phòng ban, phòng ảo, …)   [Đang sử dụng]
│   ├── Chấm công .......... Tổng quan · Công của tôi · Bảng công · Yêu cầu chấm công · Quản trị/Cấu hình theo quyền   [Đang sử dụng]
│   ├── Lương .............. tp_enterprise_ops.menu_payroll_reconcile (đối soát đầu vào)   [Chưa phát hành]
│   ├── Tuyển dụng ......... tp_enterprise_ops.menu_recruitment_pipeline   [Chưa phát hành]
│   └── Đánh giá ........... trang trạng thái   [Chưa phát triển]
├── Văn phòng số
│   ├── Thông báo nội bộ ... tp_digital_office (tab trong nội dung, không còn sidebar lồng)   [Đang sử dụng]
│   ├── Đề xuất và Phê duyệt  tp_request.menu_root (hệ thống Yêu cầu hiện có)   [Đang sử dụng]
│   ├── Lịch làm việc ...... calendar.mail_menu_calendar   [Đang sử dụng]
│   └── Đặt phòng họp ...... tp_personal_tools.menu_meeting_room_booking (calendar.event + tp.meeting.room)   [Đang sử dụng]
├── Lập KH và Báo cáo (2 mục ngang hàng)
│   ├── Lập kế hoạch mục tiêu  Tổng hợp · Mục tiêu quý → Kế hoạch tháng → Kế hoạch tuần (`tp_reporting.action_plans`)   [Chưa phát hành]
│   └── Báo cáo               Tổng quan · Cá nhân · Phòng ban · Công ty · Việc cần xử lý · Cấu hình mẫu & lịch (`tp_reporting.menu_*`)   [Chưa phát hành]
├── Việc cá nhân (ứng dụng riêng)
└── Kho thiết bị (ứng dụng riêng)
```

Trạng thái ghi trong ngoặc là trạng thái trên **Production**. Trên DEV/REVIEW, các mục “Chưa phát hành” mở được chức năng thật nếu người dùng có quyền.

## 3. Một nguồn cấu hình

`custom_addons/tp_web_home/static/src/navigation/nav_catalog.js` (`NAV_GROUPS`) là nguồn duy nhất cho:

- ô Trang chủ (`buildNavHomeTiles`);
- menu 9 chấm (`buildNavDrawerGroups`, mỗi nhóm một tab);
- tìm kiếm toàn cục (`buildNavSearchItems`);
- sidebar nhóm (`TpGroupSidebar`);
- breadcrumb Nhóm › Mục › Trang (`navContext`);
- nhãn trạng thái.

Cách tính trạng thái của một mục:

1. Mục có `feature` chưa phát hành theo `session.tp_release` → **Chưa phát hành**.
2. Mục không có nguồn chức năng (không có app, menu hay action) → **Chưa phát triển**.
3. Còn lại, nếu người dùng thấy ít nhất một menu nguồn trong cây menu đã lọc quyền → **Đang sử dụng**.
4. Người dùng không thấy menu nguồn nào → mục bị ẩn.

Nhóm bị ẩn khi không còn mục “Đang sử dụng” hoặc “Chưa phát hành”.

Trang nhóm và trang trạng thái là 14 action `ir.actions.client` tĩnh (`tp_web_home.action_nav_*`, tag `tp_web_home.nav_page`):

- 3 trang nhóm và 11 trang mục (Nhân sự và Hành chính 5, Văn phòng số 4, Lập KH và Báo cáo 2);
- không gọi API nào, không có số liệu giả hay biểu đồ;
- không hiện tên model hay stack trace;
- luôn có nút quay về nhóm.

Mỗi trang có route thương hiệu trong `brand_routes.py`/`brand_routes.js`; mục release `home.navigation_groups` cho phép chúng trên Production.

## 4. Sidebar nhóm (accordion)

`TpGroupSidebar` (`tp_hr_workspace/static/src/sidebar/group_sidebar.*`) kế thừa khung sidebar Nhân sự, nên giữ cùng thanh rail, chế độ mật độ, menu tài khoản và trợ lý AI.

| Hành vi | Cách làm |
| --- | --- |
| Mở từ ô Trang chủ | Mọi mục đều thu gọn; trang nhóm hiện danh sách mục |
| Bấm tiêu đề mục | Chỉ mở/đóng mục đó (`aria-expanded`, `aria-controls`), không điều hướng. Mục có đúng một trang thì là liên kết trực tiếp |
| Bấm mục con | Mở trang; mục con có trạng thái active rõ ràng (`aria-current="page"`) |
| Liên kết sâu / F5 / Back–Forward | Chỉ mở mục chứa trang hiện tại. Các mục dùng chung một action và chỉ khác bộ lọc (Mục tiêu quý/Kế hoạch tháng/tuần) được mở lại đúng bộ lọc, tối đa một lần cho mỗi lần khôi phục từ URL |
| Thu gọn rail | Nút riêng ở đầu sidebar, độc lập với accordion |
| Hiệu ứng | Mũi tên xoay; mở/đóng 180 ms (`grid-template-rows`); tắt khi `prefers-reduced-motion` hoặc chọn “Giảm chuyển động” |
| Nhãn dài | Xuống dòng, không cắt chữ |
| Badge | Chỉ số thật (yêu cầu chờ duyệt, yêu cầu chấm công, thông báo chưa đọc). Mục đang thu gọn hiện tổng |
| Bàn phím | Tab/Enter/Space trên nút thật; focus ring rõ |
| Mobile | Ngăn kéo phủ có nền mờ; chọn mục con, bấm nền hoặc Esc thì đóng; không khóa cuộn trang |

Mỗi nhóm chỉ có một không gian điều hướng:

- Sidebar riêng của Nhân sự, Chấm công, Yêu cầu và Báo cáo tự tắt khi ứng dụng thuộc nhóm (`isGroupedApp`).
- Thông báo nội bộ chuyển sidebar riêng thành thanh tab.
- Bảng lọc của Lịch là bộ lọc nội dung, không phải sidebar.

Mỗi addon đăng ký một bộ chuyển (adapter) vào `registry.category("tp_nav_adapters")` để sidebar nhóm biết màn hình con thuộc trang nào và lấy badge. Không addon nào phụ thuộc chéo vào code của addon khác.

## 5. Bảng ánh xạ menu cũ → mới

| Điểm vào cũ | Vị trí mới | URL cũ |
| --- | --- | --- |
| Ô **Nhân sự** (`tp_hr_workspace.menu_hr`) | Nhân sự và Hành chính › Nhân sự | giữ (`/app/nhan-su/...`) |
| Ô **Chấm công** (`tp_hr_attendance.menu_root`) | Nhân sự và Hành chính › Chấm công | giữ (`/app/cham-cong/...`) |
| Chấm công › Yêu cầu (`tp_request.menu_att_requests_hub`) | Nhân sự và Hành chính › Chấm công › Yêu cầu chấm công | giữ (`/app/cham-cong/yeu-cau`) |
| Đối soát lương (`tp_enterprise_ops.menu_payroll_reconcile`) | Nhân sự và Hành chính › Lương | giữ |
| Tuyển dụng (`tp_enterprise_ops.menu_recruitment_root`) | Nhân sự và Hành chính › Tuyển dụng | giữ |
| Ô **Thông báo** (`tp_digital_office.menu_digital_office_root`) | Văn phòng số › Thông báo nội bộ | giữ (`/app/van-phong-so/thong-bao`) |
| Ô **Yêu cầu phê duyệt** (`tp_request.menu_root`) | Văn phòng số › Đề xuất và Phê duyệt | giữ (URL action hiện hành) |
| Ô **Lịch** (`calendar.mail_menu_calendar`) | Văn phòng số › Lịch làm việc | giữ (`/app/ca-nhan/lich-lam-viec`) |
| (mới) | Văn phòng số › Đặt lịch họp và công tác (tên cũ Đặt phòng họp, đổi ở MEETING-SCHEDULE-GOV-001) | `/app/van-phong-so/lich-hop-cong-tac`, alias `/app/van-phong-so/dat-phong-hop` |
| Báo cáo (`tp_reporting.menu_root`) | Lập KH và Báo cáo › Lập kế hoạch mục tiêu / Báo cáo (alias `/muc-tieu-quy`, `/ke-hoach-thang`, `/ke-hoach-tuan`, `/theo-doi-duyet`) | giữ + alias sạch |
| (đã gỡ ở DEC-088) | Hội đồng quản trị | trả 404 sạch + nút Về Trang chủ |
| Ô **Việc cá nhân** | không đổi | giữ |
| Ô **Kho thiết bị** | không đổi | giữ |
| KH-KD, Trao đổi | **không khôi phục**; vẫn thu hồi trên Production (`DEC-085`) | — |

Route nhóm mới có dạng `/app/ung-dung/<nhóm>[/<mục>]`, ví dụ `/app/ung-dung/van-phong-so/dat-phong-hop`. URL cũ không bị thay hàng loạt.

## 6. Danh sách chức năng theo trạng thái (Production)

- **Đang sử dụng:**
  - Nhân sự (gồm phòng ảo);
  - Chấm công (Tổng quan, Công của tôi, Bảng công, Yêu cầu chấm công, Quản trị/Cấu hình theo quyền);
  - Thông báo nội bộ, Đề xuất và Phê duyệt, Lịch làm việc, Đặt phòng họp;
  - Việc cá nhân, Kho thiết bị.
- **Chưa phát hành:**
  - Lương (đối soát đầu vào; chưa có tính lương), Tuyển dụng;
  - Lập kế hoạch mục tiêu (Mục tiêu quý / Kế hoạch tháng / Kế hoạch tuần), Báo cáo.
- **Chưa phát triển:**
  - Đánh giá.

## 7. Đặt phòng họp

Đặt phòng họp không tạo bảng mới:

- Action `tp_personal_tools.action_meeting_room_booking` mở `calendar.event` với `tp_room_booking=True`.
- Lịch mở ở dạng tuần; sự kiện mới mặc định là loại “Cuộc họp”.
- Kiểm tra trùng phòng hiện có của `tp.meeting.room` vẫn áp dụng.
- Menu nằm dưới `calendar.mail_menu_calendar` với quyền `base.group_user`, giống Lịch.

## 8. Giới hạn đã biết

- Không gian Tuyển dụng/Lương (`tp_enterprise_ops`, chỉ có trên DEV) vẫn còn khung điều hướng bên trong riêng; trên Production cả hai mục là trang “Chưa phát hành”.
- Báo cáo (`tp_reporting`) đang có thay đổi dở của phiên khác. NAV-GROUPS-001 chỉ thêm adapter và tắt sidebar riêng (`shell.js`), không đưa code Reporting đang làm sang Production.
- Trên mobile, breadcrumb được rút gọn bằng dấu “…”.
- Icon chỉ dùng tên có glyph trong bộ Material Symbols rút gọn của Odoo. Đã thay `event`, `timeline` và `dashboard` vì không có glyph.
- Trong mục Thông báo nội bộ, trang con đầu tiên trùng tên mục (“Thông báo nội bộ”). Trang Đặt phòng họp vẫn mang tiêu đề màn hình “Lịch làm việc”.
