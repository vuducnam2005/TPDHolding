# ANN-UI-002 — Deploy và rollback (Trung tâm Thông báo, nhiều tệp đính kèm)

Phạm vi: chỉ `tp_digital_office` (`20.0.2.0.0` → `20.0.2.1.0`). `tp_web_home` và
`tp_branding` không đổi mã nên không nâng cấp. Các bước chung xem
[README](README.md#các-bước-chung-khi-deploy-addon-lên-pc-server).

## Điểm riêng

- **Migration `20.0.2.1.0/post-migrate.py` có ghi dữ liệu:** các dòng `ir.attachment`
  có `res_model='tp.announcement'` nhưng không còn nằm trong `attachment_ids` của thông
  báo (tệp đã bị bỏ trước đây) được đặt `res_id = NULL`. Không xóa dòng, không xóa tệp
  trong filestore; bản sao của phiên bản (`tp.announcement.version`) không bị đụng.
  Vì vậy phải backup DB **và** filestore trước.
- Không thêm bảng, không đổi quyền. Bộ asset đổi (`announcement_files.*`,
  `announcement_editor.js`, `announcement_workspace.*`) nên cần biên dịch lại bundle.
- Giới hạn tệp: 20 MB/tệp, 20 tệp, 100 MB/thông báo; tuyến tải lên đặt
  `max_content_length` 21 MB, dưới giới hạn 100 MB/request của Cloudflare Tunnel.

## Trình tự

1. Server sạch (`git status --porcelain` rỗng, trừ tệp sửa tay đã biết
   `custom_addons/tp_reporting/static/src/shell.js` — ghi SHA256 trước/sau, không đụng).
2. Backup `C:\TANPHAT-backups\ann-ui-002\<mốc>\`: `tp_tanphat_dev.dump`
   (`pg_restore -l` + SHA256), `filestore.tar.gz`, `source-pre.tar.gz`.
   Ghi trước: số dòng `ir_attachment` thuộc `tp.announcement` và số dòng sẽ bị tách
   (truy vấn `SELECT` giống migration).
3. `git merge --ff-only <sha>`.
4. Tạm dừng `tp-odoo` (tránh cron giữ khóa), chạy
   `-u tp_digital_office --without-demo=True --no-http --stop-after-init --max-cron-threads=0`
   bằng `docker compose run --rm --no-deps -T odoo …`; yêu cầu `rc=0`, `0` ERROR/CRITICAL,
   log có dòng `ANN-UI-002: N detached announcement file rows made creator-only`.
5. `regenerate_assets_bundles()` + biên dịch sẵn `web.assets_web`; chỉ khởi động lại
   `tp-odoo`. Không đụng `tp-postgres`, `tp-tunnel`, `9router` (`localhost:20128`).
6. Kiểm chỉ đọc (ORM `cr.rollback()`): version module `20.0.2.1.0`, số thông báo/tệp/
   người nhận không đổi, tệp đang đính kèm vẫn có `res_id`.
7. Kiểm public `https://tpdholding.vn`: `/web/health` 200, `/app/van-phong-so/thong-bao`
   ẩn danh 303, bundle JS mới có marker `TpAnnFileBox`, `AnnUploadQueue`,
   `TpAnnRichEditor`, `tp_announcement_publish_check`; CSS có `.tp-ann-drop`.
   Không tạo thông báo giả, không gửi thử tới nhân viên thật trên server.

## Rollback

- **Mã:** revert commit, push, `git merge --ff-only`, `-u tp_digital_office` lại và
  biên dịch asset. Dòng `ir.attachment` đã bị tách vẫn an toàn với mã cũ (chỉ người tải
  lên/hệ thống đọc được).
- **Dữ liệu:** chỉ khi lỗi nghiêm trọng và đã báo người dùng — khôi phục dump của bước 2
  theo README (mọi thông báo/tệp tạo sau mốc backup sẽ mất).
