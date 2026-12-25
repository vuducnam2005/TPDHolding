# ANN-ADMIN-003 — Triển khai và rollback (thanh bên Thông báo, sửa cuộn, quản trị chỉ Admin gốc)

Phạm vi: chỉ `tp_digital_office` (`20.0.2.1.0` → `20.0.2.2.0`). `tp_web_home`,
`tp_admin_delegation` không đổi mã nên không nâng cấp. Các bước chung xem
[README](README.md#các-bước-chung-khi-deploy-addon-lên-pc-server). Quyết định:
[DEC-075](../../docs/DECISIONS.md). Nghiệm thu: [ANN_ADMIN_003_ACCEPTANCE](../../docs/demo/ANN_ADMIN_003_ACCEPTANCE.md).

## Điểm riêng

- **Đổi quyền.** Bản này bỏ 6 dòng ACL `tp_admin_delegation.group_full_admin` trên
  `tp.announcement`, `tp.announcement.grant`, `.recipient`, `.ack`, `.version` và `.history`.
  - Odoo tự xóa các dòng `ir.access` này khi nâng cấp (Odoo 20 dùng `ir.access`/bảng `ir_access`, không còn `ir.model.access`).
  - Admin ủy quyền sẽ không còn thấy:
    - Toàn bộ thông báo;
    - sổ quyền phát;
    - Nhật ký quản trị;
    - thông báo riêng không gửi tới họ.
  - Quyền phát và hộp thư của chính họ không đổi.
  - Không thu hay sửa bản ghi `tp.announcement.grant` nào. Không đổi nhóm của người dùng nào.
- **Migration `20.0.2.2.0/post-migrate.py`** thêm cột `tp_announcement_history.company_id`
  (ORM tự tạo cột) rồi điền `company_id` cho các dòng cũ theo thông báo của dòng đó.
  Migration không xóa gì.
- Phải backup DB **và** filestore trước khi đổi quyền hoặc chạy migration (yêu cầu của người dùng).
- Bộ asset đổi (`announcement_workspace.js/.xml/.scss`) nên phải biên dịch lại bundle.

## Trình tự

1. **Kiểm server sạch.** `git status --porcelain` phải rỗng, trừ tệp sửa tay đã biết
   `custom_addons/tp_reporting/static/src/shell.js`: ghi SHA256 trước và sau, không đụng vào tệp này.
2. **Backup** vào `C:\TANPHAT-backups\ann-admin-003\<mốc>\`:
   - `tp_tanphat_dev.dump`, kèm `pg_restore -l` và SHA256;
   - `filestore.tar.gz`;
   - `source-pre.tar.gz`.

   Ghi trước các số liệu chỉ đọc: số thông báo, số người nhận, số quyền phát,
   số dòng `tp_announcement_history`, số Admin ủy quyền còn hiệu lực, và các dòng
   xmlid `ir_model_data` có tên `access_tp_announcement%full_admin` (bảng ACL là `ir_access`).
3. **Cập nhật mã:** `git merge --ff-only <sha>`.
4. **Nâng cấp module.**
   - Tạm dừng `tp-odoo` để tránh cron giữ khóa.
   - Bằng `docker compose run --rm --no-deps -T odoo …`, chạy
     `-u tp_digital_office --without-demo=True --no-http --stop-after-init --max-cron-threads=0`.
   - Yêu cầu: `rc=0`, `0` dòng ERROR/CRITICAL, log có dòng
     `ANN-ADMIN-003: N announcement history rows linked to their company`.
5. **Biên dịch asset và khởi động lại.**
   - Chạy `regenerate_assets_bundles()` và biên dịch sẵn `web.assets_web`.
   - Chỉ khởi động lại `tp-odoo`.
   - Không đụng `tp-postgres`, `tp-tunnel`, và `9router` (`localhost:20128`).
6. **Kiểm chỉ đọc bằng ORM** (`cr.rollback()`):
   - version module là `20.0.2.2.0`;
   - số thông báo, người nhận, quyền phát không đổi;
   - các dòng `access_tp_announcement*_full_admin` đã hết;
   - `tp_announcement_history.company_id` không còn NULL ở dòng có thông báo;
   - Admin gốc thật vẫn là `is_announcement_admin`; mọi Admin ủy quyền thì không.
7. **Kiểm public** `https://tpdholding.vn`:
   - `/web/health` trả 200;
   - `/app/van-phong-so/thong-bao` và `?muc=toan-bo` khi chưa đăng nhập trả 303;
   - bundle JS mới có marker `tp_announcement_nav_data`, `tp_takeover_announcement`,
     `tp_announcement_admin_log`, `tp-ann-sb-leaf`;
   - CSS có `.tp-ann-shell`, `.tp-ann-main`, `.tp-ann-sb`.

   Không tạo thông báo giả, không gửi thử tới nhân viên thật.

## Rollback

- **Mã.** Revert commit, push, `git merge --ff-only`, chạy lại `-u tp_digital_office` và
  biên dịch asset.
  - Các dòng ACL `full_admin` cũ được tạo lại từ `ir.access.csv` của bản cũ.
  - Cột `company_id` của `tp_announcement_history` còn lại; mã cũ không dùng nhưng cũng không hại.
- **Dữ liệu.** Chỉ khôi phục khi lỗi nghiêm trọng và đã báo người dùng: dùng dump ở bước 2
  theo README. Mọi thông báo, quyền và nhật ký tạo sau mốc backup sẽ mất.
