# ops/runbooks/

## Runbook đang dùng

| Runbook | Dùng cho |
| --- | --- |
| [Giao bản liên tục và đồng bộ Git PC server](../../docs/operations/TP_CONTINUOUS_DELIVERY_POLICY.md) | Quy trình commit → push → deploy, phạm vi quyền, kiểm public |
| [LOCAL_DEVELOPMENT.md](LOCAL_DEVELOPMENT.md) | Chạy Odoo local trên Windows (PostgreSQL 55432, 18069/18079) |
| [BACKUP_RESTORE.md](BACKUP_RESTORE.md) | Backup và diễn tập khôi phục local |
| [SAMPLE_DATA_CLEANUP_AND_TEST.md](SAMPLE_DATA_CLEANUP_AND_TEST.md) | Hai database local, dữ liệu sạch và dữ liệu test (DEC-037) |
| [Quy tắc giữ dữ liệu local](../../docs/operations/TP_LOCAL_STORAGE_RETENTION.md) | `.local/`, archive, cách khôi phục |
| [AI_CONNECT_001_DEPLOY_AND_ROLLBACK.md](AI_CONNECT_001_DEPLOY_AND_ROLLBACK.md) | Gateway AI độc lập `tp-9router` trên `PAC-PC`, vị trí bí mật, kiểm tra kết nối & rollback |
| [HR_VIRTUAL_AND_ATT_LEAVE_LATE_001_DEPLOY_AND_ROLLBACK.md](HR_VIRTUAL_AND_ATT_LEAVE_LATE_001_DEPLOY_AND_ROLLBACK.md) | Phòng ảo Nhân sự & Đơn nghỉ phép/Đi muộn tích hợp Chấm công (DEV deploy `45542785`, cổng `"deploy tpd"` & rollback) |
| [ATT_REQUEST_HUB_001_DEPLOY_AND_ROLLBACK.md](ATT_REQUEST_HUB_001_DEPLOY_AND_ROLLBACK.md) | Mục “Yêu cầu” thống nhất trong Chấm công cho 8 loại đơn & bắt buộc Quản lý trực tiếp (DEV deploy `36ee4142`, cổng `"deploy tpd"` & rollback) |

Runbook của hạng mục đang làm, hoặc được tài liệu đang sửa dẫn tới, tạm để ở đây.
Chuyển vào `history/` khi hạng mục đóng và các tài liệu dẫn tới đã commit:
[ANN_UI_002](ANN_UI_002_DEPLOY_AND_ROLLBACK.md),
[CORP_REPORT_001](CORP_REPORT_001_DEPLOY_AND_ROLLBACK.md),
[EQUIP_001](EQUIP_001_DEPLOY_IMPORT_AND_ROLLBACK.md),
[HR_EMPLOYEE_ORDER / AUTH-SESSION-001](HR_EMPLOYEE_ORDER_DEPLOY_AND_ROLLBACK.md) và
[UI_TABLE_FILTER_001](UI_TABLE_FILTER_001_DEPLOY_AND_ROLLBACK.md).

## Các bước chung khi deploy addon lên PC server

Các bước dưới đây là phần lặp lại trong các runbook theo task. Phần riêng của từng
hạng mục, như migration, kiểm dữ liệu hay điều kiện rollback, viết trong runbook
của hạng mục đó.

1. Trên server (`C:\Projects\TANPHAT-ONE`): `git fetch origin` và `git status --porcelain`
   phải rỗng. Ghi lại version module đang cài.
2. Backup vào `C:\TANPHAT-backups\<task>\<mốc>\`: dump `tp_tanphat_dev` bằng
   `docker exec tp-postgres pg_dump -U tp_odoo -Fc tp_tanphat_dev`, kiểm bằng
   `pg_restore -l` và ghi SHA256.
3. `git merge --ff-only <sha đã push>`. Sau bước này `git status` phải rỗng.
4. Nếu đổi model, data hoặc view, nâng cấp module:
   `docker exec -w /workspace tp-odoo python3 odoo-bin -c /workspace/docker.odoo.conf -d tp_tanphat_dev -u <module> --without-demo=True --no-http --stop-after-init --max-cron-threads=0`.
   Yêu cầu `rc=0` và không có dòng ERROR/CRITICAL. Thay đổi chỉ gồm tài liệu thì bỏ
   bước 4 và 5.
5. Chỉ `docker restart tp-odoo`; không đụng `tp-postgres`, `tp-tunnel`. Chờ
   `/web/health` trả 200.
6. Kiểm public `https://tpdholding.vn` (`scripts/verify_public_urls.py`). Không tạo dữ
   liệu giả hay phiên đăng nhập cạnh tranh trên server.

Rollback:

- **Mã:** revert commit trên laptop, push, rồi `git merge --ff-only` như bước 3. Không sửa
  tay trên server.
- **Dữ liệu:** chỉ khi lỗi nghiêm trọng và đã báo người dùng, vì mọi dữ liệu tạo sau mốc
  backup sẽ mất. Trình tự:
  1. `docker stop tp-odoo`.
  2. `docker cp <dump> tp-postgres:/tmp/`.
  3. `docker exec tp-postgres pg_restore -U tp_odoo --clean --if-exists -d tp_tanphat_dev /tmp/<dump>`.
  4. `docker start tp-odoo`.

## Lịch sử (`history/`)

Runbook của các hạng mục đã deploy và đóng. Chúng ghi lại các bước đã chạy và mốc
backup của bản phát hành đó. Thay đổi trên server sau đó không được cập nhật vào các
runbook này.

| Nhóm | Runbook |
| --- | --- |
| Nhân sự | [HR_001](history/HR_001_IMPORT_AND_ROLLBACK.md), [HR_ACCOUNT_ROLE_001](history/HR_ACCOUNT_ROLE_001_DEPLOY_AND_ROLLBACK.md), [HR_AUTH_FOCUS_009](history/HR_AUTH_FOCUS_009_DEPLOY_AND_ROLLBACK.md), [HR_BANK_001](history/HR_BANK_001_DEPLOY_AND_ROLLBACK.md), [HR_BANK_002](history/HR_BANK_002_DEPLOY_AND_ROLLBACK.md), [HR_CORRECTION_008](history/HR_CORRECTION_008_DEPLOY_AND_ROLLBACK.md), [HR_DASH_001](history/HR_DASH_001_DEPLOY_AND_ROLLBACK.md), [HR_DELETE_010](history/HR_DELETE_010_DEPLOY_AND_ROLLBACK.md), [HR_EMPLOYEE_CODE_003](history/HR_EMPLOYEE_CODE_003_DEPLOY_AND_ROLLBACK.md), [HR_EMP_014](history/HR_EMP_014_DEPLOY_AND_ROLLBACK.md), [HR_LOGIN_RENAME_001](history/HR_LOGIN_RENAME_001_DEPLOY_AND_ROLLBACK.md), [HR_UI_011](history/HR_UI_011_DEPLOY_AND_ROLLBACK.md), [IDENTITY_ORG_001](history/IDENTITY_ORG_001_DEPLOY_AND_ROLLBACK.md) |
| Chấm công, ENTI, trợ lý AI | [HR_ATTENDANCE_001](history/HR_ATTENDANCE_001_DEPLOY_AND_ROLLBACK.md), [ENTI_LIVE_001](history/ENTI_LIVE_001_DEPLOY_AND_ROLLBACK.md), [AI_ASSISTANT_HR_ATT_001](history/AI_ASSISTANT_HR_ATT_001_DEPLOY_AND_ROLLBACK.md) |
| Tài khoản, admin, đăng nhập | [ACCOUNT_SECURITY_001](history/ACCOUNT_SECURITY_001_DEPLOY_AND_ROLLBACK.md), [ADMIN_ACCOUNT_POLICY_001](history/ADMIN_ACCOUNT_POLICY_001_DEPLOY_AND_ROLLBACK.md), [ADMIN_DELEGATE_001](history/ADMIN_DELEGATE_001_DEPLOY_AND_ROLLBACK.md), [PASSKEY_001](history/PASSKEY_001_DEPLOY_AND_ROLLBACK.md) |
| Đề nghị (Request) | [TP_REQUEST_001](history/TP_REQUEST_001_DEPLOY_AND_ROLLBACK.md), [REQ_ROUTE_001](history/REQ_ROUTE_001_DEPLOY_AND_ROLLBACK.md) |
| Khác | [DEPLOY_MEDIA_001](history/DEPLOY_MEDIA_001_DEPLOY_AND_ROLLBACK.md) (filestore), [UI_DEMO_001](history/UI_DEMO_001.md) (demo đã ngừng) |

Sáu script `deploy-*.ps1` đã bị gỡ. Chúng chép gói phát hành lên server theo cách cũ,
trước khi server deploy bằng Git. Không chạy lại các script này. Lấy lại để đối chiếu:

```powershell
git show archive/runbook-scripts-20261201:ops/runbooks/deploy-hr-bank002.ps1
```

Danh sách: `deploy-enti-attendance002.ps1`, `deploy-hr-attendance.ps1`,
`deploy-hr-bank001.ps1`, `deploy-hr-bank002.ps1`,
`deploy-hr-employee-code003.ps1`, `deploy-tp-request001.ps1`.

Runbook mới đặt ở thư mục này với tên `<TASK>_DEPLOY_AND_ROLLBACK.md`. Khi hạng mục
đóng, chuyển runbook vào `history/` và sửa liên kết tới nó.
