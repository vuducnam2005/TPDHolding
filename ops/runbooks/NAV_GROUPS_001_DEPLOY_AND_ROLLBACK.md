# NAV-GROUPS-001 — Triển khai và rollback

Phạm vi: chỉ điều hướng (OWL/QWeb/SCSS, 21 `ir.actions.client` tĩnh, một act_window và một menu cho Đặt phòng họp, route thương hiệu, mục release). Không có migration, không đổi model/ACL/record rule, không đổi dữ liệu nghiệp vụ. Thiết kế: [NAV_GROUPS_001_DESIGN.md](../../docs/ui/NAV_GROUPS_001_DESIGN.md).

## Module cần nâng cấp

```text
tp_web_home,tp_branding,tp_hr_workspace,tp_hr_attendance,tp_request,tp_digital_office,tp_personal_tools
```

`tp_reporting` chỉ đổi JS (`static/src/shell.js`): bundle tự build lại theo nội dung file, không cần `-u`.

## DEV/REVIEW (PAC-PC)

Trước và sau khi deploy, ghi nhận trạng thái VPS Hyper-V `admin` bằng lệnh chỉ đọc. Không thao tác VM, mạng hay Docker Desktop.

```powershell
Get-VM -Name admin | Select-Object Name,State,Status,MemoryAssigned,ProcessorCount,Uptime
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Projects\TANPHAT-ONE\scripts\tp_env_ctl.ps1 deploy-dev -Ref origin/dev -Modules "tp_web_home,tp_branding,tp_hr_workspace,tp_hr_attendance,tp_request,tp_digital_office,tp_personal_tools"
```

Kết quả mong đợi: `DEV DEPLOYED OK: sha=<sha> health=200 env=dev-review`. Log `tp-dev-odoo` không có `ERROR`/`Traceback`.

Lưu ý: môi trường DEV chỉ lắng nghe nội bộ tại `http://127.0.0.1:8079` (`https://tpdholding.vn` phục vụ Production `8069`). Để xem DEV, dùng cổng chuyển tiếp SSH từ laptop. Cách này không đổi gì trên server.

```powershell
ssh -F D:/TANPHAT-SSH/config -N -L 18089:127.0.0.1:8079 server-pc
```

Sau đó mở `http://localhost:18089/odoo`.

## Kiểm tra sau triển khai

1. Trang chủ hiện đúng các ô theo quyền, tối đa 6. “Tất cả ứng dụng” là nút phụ. Không còn ô Nhân sự, Chấm công, Thông báo, Lịch hay Yêu cầu phê duyệt đứng riêng.
2. Mở từ ô thì mọi mục trong sidebar thu gọn. Bấm tiêu đề chỉ mở/đóng, bấm mục con mới điều hướng. Mục con hiện trạng thái active.
3. F5 hoặc dán liên kết sâu (ví dụ `/app/cham-cong/yeu-cau`): chỉ mục Chấm công mở, đúng mục con active.
4. URL cũ còn chạy: `/app/nhan-su`, `/app/cham-cong/...`, `/app/van-phong-so/thong-bao`, `/app/ca-nhan/lich-lam-viec`.
5. `/app/ung-dung/hoi-dong-quan-tri` và các trang “Chưa phát hành/Chưa phát triển” là trang tĩnh, có nút quay về nhóm, không có lỗi console.
6. Đặt phòng họp: tạo cuộc họp trùng phòng phải bị chặn bởi kiểm tra hiện có.
7. Mobile ≤ 767px: ngăn kéo mở/đóng; chọn mục con thì đóng ngăn kéo.
8. Production: KH-KD và Trao đổi vẫn bị thu hồi (`DEC-085`).

## Production

Chỉ làm khi người dùng ra lệnh rõ “deploy tpd”. Quy trình theo `release-prod` của runbook tách môi trường: backup tự động, tag `rel-YYYYMMDD-NNN`, cherry-pick cô lập nếu `dev` chứa thay đổi chưa phát hành, không chép dữ liệu DEV.

## Rollback

Không có thay đổi dữ liệu, nên rollback chỉ là quay code:

1. DEV: `git revert` commit NAV-GROUPS-001 trên `dev`, push, rồi chạy lại `deploy-dev` với cùng danh sách module. Việc nâng cấp sẽ gỡ 21 action `tp_web_home.action_nav_*`, cùng `action_meeting_room_booking` và `menu_meeting_room_booking`. Các sự kiện lịch đã tạo vẫn còn trong `calendar.event`.
2. Production: `scripts/tp_env_ctl.ps1 rollback` về tag phát hành trước (`Mode app`), không cần khôi phục DB.
3. Trình duyệt người dùng: chỉ cần `Ctrl+F5`. Tùy chọn giao diện sidebar nhóm lưu trong `localStorage` `tp_nav_ui:v1:*`; để lại không gây hại.
