# TP Device Gateway — Sổ tay vận hành, cắt chuyển và Rollback (`SenseFace 7B -> TPD`)

> [!IMPORTANT]
> **Trạng thái vận hành hiện tại (18/12/2026 — `rel-20261218-005 / 1f22cb8a`):** TPD đã **thay thế hoàn toàn ENTI** trong luồng vận hành chấm công và quản lý khuôn mặt hai chiều trên ZKTeco SenseFace 7B (`192.168.1.74`, `SN=8116244400150`, firmware `ZAM70-NF70VA-Ver3.0.5`). Cron ENTI đã tắt (`active=false`), nguồn `enti_api` chuyển `retired`, trên `PAC-PC` đã tắt `\TPD-ENTI-Autostart`, dừng `Enti.exe` & `ServerWatchdog.exe` (`0` tiến trình), tắt rule firewall ENTI và sao lưu toàn bộ tại `C:\TANPHAT-backups\enti-retire-20261218\`. Đã đối soát trực tiếp `39/39` hồ sơ từ máy thật (`38` đã xác nhận, `1` chưa đăng ký) và giữ nguyên 100% `48/48` khuôn mặt có sẵn trên máy. Xem chi tiết hướng dẫn, ma trận quyền 3 nhóm Admin và ghi nhận trung thực phần quét mặt vật lý tại [FACE_DATA_AND_ENTI_RETIREMENT_001_ACCEPTANCE.md](../demo/FACE_DATA_AND_ENTI_RETIREMENT_001_ACCEPTANCE.md).

---

## 1. Sơ đồ luồng dữ liệu

```mermaid
flowchart LR
    SF["ZKTeco SenseFace 7B\nIP: 192.168.1.74\nSN: 8116244400150\nADMS iClock Proxy/1.09"]
    FW["Windows Firewall (PAC-PC)\nAllow 192.168.1.74 -> :8091\nBlock-Others mọi IP khác"]
    GW["tp-device-gateway (Docker)\nLAN: 192.168.1.162:8091\nAdmin/Health: 127.0.0.1:8092\nAllowlist IP + SN + Rate limit"]
    SQLITE["Hàng đợi bền vững cục bộ\nSQLite WAL\n/data/gateway_queue.db"]
    ODOO["tp-prod-odoo (Docker nội bộ)\nPOST /tp/internal/device-gateway/ingest\nPOST /tp/internal/device-gateway/heartbeat\nXác thực HMAC-SHA256 + chặn header public/CF"]
    BIZ["tp_hr_attendance 20.0.5.4.0\nChống trùng 3 tầng + Ghép mã chính xác\nƯu tiên: Điều chỉnh duyệt > Khóa/clear_day > Gateway > Import"]
    DB["PostgreSQL tp_tanphat_dev\ntp-postgres:5433\n(Gateway KHÔNG chạm trực tiếp DB)"]
    BUS["Odoo Bus\nKênh: tp_hr_attendance/updated"]
    UI["Giao diện TPD Realtime\nTổng quan · Bảng công · Chấm công của tôi\n(Không F5, giữ bộ lọc & ngày đang chọn)"]

    SF -->|"HTTP LAN (không qua Cloudflare/Internet)"| FW
    FW --> GW
    GW -->|"Ghi trước khi ACK OK: N"| SQLITE
    SQLITE -->|"Đẩy ngay + tự gửi bù khi Odoo phục hồi"| ODOO
    ODOO --> BIZ
    BIZ --> DB
    BIZ --> BUS
    BUS --> UI
```

---

## 2. Kết quả khảo sát giao thức & Cổng thực tế đã triển khai

### 2.1. Bằng chứng giao thức thực tế (khảo sát chỉ-đọc trên PAC-PC ngày 18/12/2026)

- **Thiết bị:** ZKTeco SenseFace 7B, IP LAN `192.168.1.74`, Serial Number `8116244400150`.
- **Bằng chứng gói tin thực tế (`PktMon` chỉ-đọc trên `192.168.1.162:8081`):**
  - Thiết bị gửi định kỳ mỗi ~2 giây: `GET /iclock/getrequest?SN=8116244400150 HTTP/1.1` với `User-Agent: iClock Proxy/1.09`.
  - Xác nhận máy sử dụng giao thức chuẩn **ZKTeco iClock / ADMS PUSH HTTP** (không dùng giao thức đóng riêng không thể giải mã).
- **Đối soát mã nhân viên thực tế:**
  - `39/39` nhân viên đang chấm công có mã PIN số nguyên duy nhất (`1`..`69` trong hồ sơ xuất từ thiết bị) khớp chính xác `39/39` mã `keyNV` đang dùng trên Production (`tp_ma_nhan_vien_nguon_cham_cong`, `source_id=3`).
  - Toàn bộ `44,169` lượt chấm lịch sử trên máy gửi `Status=0` (`Vào`). Khi máy gửi rõ trạng thái `Status=1` (`Ra`), hệ thống dùng đúng trạng thái máy; khi chỉ có `Status=0` nhiều lượt trong ngày, hệ thống áp dụng quy tắc hiện hành (1 lượt → thiếu giờ ra / đang làm, từ 2 lượt → sớm nhất vào / muộn nhất ra); nếu nhận mã trạng thái lạ không xác định, hệ thống đánh dấu cần kiểm tra (`review`) thay vì tự đoán hay tạo ngày công giả.
- **Không lưu sinh trắc học:** Handshake `GET /iclock/cdata` trả `ATTPHOTOStamp=None` và `TransFlag=TransData AttLog`; mọi bảng ảnh/khuôn mặt/vân tay (`ATTPHOTO`, `BIODATA`, `BIOPHOTO`, `FACE`, `USERPIC`, `FINGERTMP`) bị bỏ qua an toàn, không lưu payload gốc sinh trắc học.

### 2.2. Các route của `tp-device-gateway` và trạng thái xác minh

| Listener | Route | Mục đích | Căn cứ xác minh |
|---|---|---|---|
| LAN thiết bị (`192.168.1.162:8091`) | `GET /iclock/getrequest` | Heartbeat / polling lệnh từ máy | **Đã xác minh trực tiếp bằng gói tin thật** từ SenseFace 7B `192.168.1.74` (`SN=8116244400150`, `iClock Proxy/1.09`) |
| LAN thiết bị (`192.168.1.162:8091`) | `GET /iclock/cdata` | ADMS handshake / trả cấu hình `Stamp`, `ATTPHOTOStamp=None`, `TransFlag=TransData AttLog` | Tài liệu ZKTeco ADMS/iClock + kiểm thử simulator E2E DEV/PROD |
| LAN thiết bị (`192.168.1.162:8091`) | `POST /iclock/cdata` | Nhận `table=ATTLOG` (sự kiện chấm công) và trả `OK: <N>` | Tài liệu ZKTeco ADMS/iClock + kiểm thử simulator E2E DEV/PROD |
| LAN thiết bị (`192.168.1.162:8091`) | `POST /iclock/devicecmd` | Nhận ACK lệnh thiết bị | Tài liệu ZKTeco ADMS/iClock + unit test |
| Nội bộ / Loopback (`127.0.0.1:8092`) | `GET /health` | Healthcheck tối giản cho Docker `HEALTHCHECK` | Đã kiểm chứng thực tế trên DEV & Production (`200 OK`) |
| Nội bộ / Loopback (`127.0.0.1:8092`) | `GET /internal/status`, `POST /internal/flush`, `GET /internal/logs`, `POST /internal/intake` | RPC quản trị đã ký HMAC-SHA256 từ `tp-prod-odoo` | Đã kiểm chứng thực tế trên DEV & Production |

> [!NOTE]
> Không thêm route thừa kiểu `/iclock/cdata/push` vì không xuất hiện trên firmware `iClock Proxy/1.09` của SenseFace 7B.

### 2.3. Bảng cổng thực tế đang sử dụng trên PAC-PC (`192.168.1.162`)

| Thành phần | Địa chỉ & Cổng | Môi trường | Phạm vi truy cập | Ghi chú |
|---|---|---|---|---|
| `tp-device-gateway` (ADMS LAN) | `192.168.1.162:8091` | Production | **Chỉ `192.168.1.74`** (Windows Firewall + Allowlist) | Không qua Cloudflare/Internet |
| `tp-device-gateway` (Admin/Health) | `127.0.0.1:8092` (và mạng Docker nội bộ `tanphat-prod-net:8092`) | Production | Chỉ local PAC-PC & `tp-prod-odoo` | Không mở ra LAN |
| `tp-prod-odoo` | `127.0.0.1:8069` | Production | `https://tpdholding.vn` (Cloudflare Tunnel); route `/tp/internal/device-gateway/*` **chặn cứng `403`** mọi request có header Cloudflare / IP public | Nâng `tp_hr_attendance 20.0.5.4.0` |
| `Enti.exe` (song song, chưa tắt) | `192.168.1.162:8081` | Production (cũ) | Giữ nguyên trong giai đoạn xác nhận | Không tắt trước khi cắt chuyển đạt |
| `tp-dev-device-gateway` | `127.0.0.1:18091` / `127.0.0.1:18092` | DEV/REVIEW | Chỉ loopback PAC-PC | Phục vụ kiểm thử simulator |
| `tp-dev-odoo` | `127.0.0.1:8079` | DEV/REVIEW | Chỉ loopback PAC-PC (`http://127.0.0.1:8079`) | ENTI vẫn ở trạng thái neutralized |

### 2.4. Lưu ý bảo mật mạng & Docker Desktop trên Windows (PAC-PC)

Docker Desktop trên Windows tạo sẵn quy tắc Inbound `Allow Public` diện rộng (`Docker Desktop Backend`) và thực hiện NAT gói tin LAN vào mạng bridge nội bộ (`172.20.0.1` trên `tanphat-prod-net`). Để chặn tuyệt đối các máy khác trong LAN:

1. **Lớp 1 — Windows Firewall (Kernel WFP, ưu tiên cao hơn rule Allow của Docker Desktop):**
   - Rule cho phép: `TPD-Device-Gateway-8091` (`192.168.1.74` → `192.168.1.162:8091`).
   - Rule chặn tường minh: `TPD-Device-Gateway-8091-Block-Others` (`0.0.0.0-192.168.1.73`, `192.168.1.75-255.255.255.255` → `192.168.1.162:8091`).
   - **Đã kiểm chứng thực nghiệm** từ máy tính khác trong cùng mạng LAN (`192.168.1.55`): kết nối TCP tới `192.168.1.162:8091` bị chặn hoàn toàn (`BLOCKED/DROPPED`).
2. **Lớp 2 — Ứng dụng `tp-device-gateway`:**
   - `TP_GW_ALLOWED_DEVICE_IPS="192.168.1.74,172.20.0.1"` (cho phép IP thiết bị hoặc NAT gateway nội bộ của Docker sau khi đã qua lớp lọc Windows Firewall).
   - `TP_GW_ALLOWED_DEVICE_SERIALS="8116244400150"` (mọi serial lạ trả `403`, đã kiểm chứng với `FAKE-SN-999`).
   - Giới hạn kích thước body (`256 KiB`), socket timeout (`10s`), rate limit (`120 req / 60s`), tách biệt cổng thiết bị (`8091`) và cổng quản trị (`8092`).
3. **Lớp 3 — Odoo `tp-prod-odoo`:**
   - Endpoint `/tp/internal/device-gateway/ingest` và `/heartbeat` chặn `403` mọi request có `CF-Connecting-IP` / `CF-Ray` / `X-Forwarded-For` public hoặc IP nguồn không thuộc mạng nội bộ/private; bắt buộc chữ ký `HMAC-SHA256` + cửa sổ thời gian chống replay (`±300s`).
   - Quyền cấu hình, đồng bộ bù, khóa/mở nhận và xem log bộ nhận chỉ mở cho **Admin hệ thống / Admin tối cao** (`_tp_is_system_admin()`), mọi thao tác đều ghi vào sổ kiểm toán `tp_nhat_ky_bo_nhan_cham_cong`.
4. **Tự khởi động sau khi PAC-PC bật lại:**
   - Service `device-gateway` nằm trong `C:\TANPHAT-prod\docker-compose.yml` với `restart: unless-stopped`, được khởi động tự động cùng `tp-prod-odoo` qua `start_docker.bat` và tác vụ `RunDocker` trong Task Scheduler.

---

## 3. Cách kiểm tra Gateway, Hàng đợi (Queue) và Log

### 3.1. Trên giao diện TPD (khuyến nghị cho Admin hệ thống / Admin tối cao)

1. Đăng nhập `https://tpdholding.vn` bằng tài khoản **Admin hệ thống** hoặc **Admin tối cao**.
2. Vào **Chấm công → Nguồn chấm công** (`/app/cham-cong/nguon-du-lieu`).
3. Trong khối **Bộ nhận máy chấm công trực tiếp (`SenseFace 7B`)**, kiểm tra:
   - Trạng thái Gateway (`Đang hoạt động` / `Mất kết nối`), Trạng thái máy chấm công (`Đang kết nối` / `Chưa kết nối` / `Ngoại tuyến`).
   - Mã thiết bị (`8116244400150`), IP thiết bị (`192.168.1.74`), Cổng LAN (`8091`), Độ trễ trung bình (`ms`).
   - Số sự kiện đang chờ trong hàng đợi, số sự kiện lỗi, số sự kiện chưa ghép mã (`pending_map`).
   - Các nút thao tác: **Kiểm tra kết nối**, **Đồng bộ bù**, **Xem log & kiểm toán** (log đã che dữ liệu nhạy cảm), **Tạm khóa nhận / Mở lại nhận**.
   - Nếu xuất hiện cảnh báo sự kiện chưa ghép mã, ghép trực tiếp theo mã PIN chính xác từ bảng **Sự kiện chưa ghép mã** (không ghép theo tên/fuzzy).

### 3.2. Kiểm tra trực tiếp trên PAC-PC qua PowerShell (`ssh server-pc`)

```powershell
# 1. Trạng thái container & healthcheck
docker ps --filter "name=tp-device-gateway" --filter "name=tp-prod-odoo" --filter "name=tp-postgres"
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8092/health | Select-Object StatusCode, Content

# 2. Kiểm tra health công khai TPD Production
Invoke-WebRequest -UseBasicParsing https://tpdholding.vn/web/health | Select-Object StatusCode, Headers
Invoke-WebRequest -UseBasicParsing https://tpdholding.vn/dang-nhap | Select-Object StatusCode

# 3. Xem log Gateway (đã tự động che secret/token)
docker logs --tail 80 tp-device-gateway

# 4. Kiểm tra trạng thái Windows Firewall cho cổng 8091
Get-NetFirewallRule -DisplayName "TPD-Device-Gateway-8091*" | Select-Object DisplayName, Enabled, Action, Direction

# 5. Kiểm tra hàng đợi SQLite WAL trực tiếp (chỉ-đọc)
docker exec tp-device-gateway python -c "
import sqlite3
c = sqlite3.connect('file:/data/gateway_queue.db?mode=ro', uri=True)
print('counts:', c.execute('SELECT status, COUNT(*) FROM queued_events GROUP BY status').fetchall())
print('devices:', c.execute('SELECT device_serial, last_ip, last_seen_at, last_punch_at, total_events_received FROM device_state').fetchall())
print('recent_pending_or_err:', c.execute(\"SELECT id, employee_code, event_time_device, status, attempts, last_error FROM queued_events WHERE status != 'delivered' ORDER BY id DESC LIMIT 10\").fetchall())
"
```

---

## 4. Xoay khóa bí mật (Secret Rotation) không gián đoạn và không sửa code

Tệp bí mật nằm ngoài Git tại `C:\TANPHAT-prod\secrets\device_gateway_secrets.json` (chỉ cấp quyền đọc cho Administrator/SYSTEM và được mount chỉ-đọc vào cả `tp-device-gateway` lẫn `tp-prod-odoo` tại `/run/tp-secrets/device_gateway_secrets.json`). Cả hai tiến trình tự phát hiện thay đổi `mtime` và nạp nóng **không cần khởi động lại container**.

Cấu trúc JSON:

```json
{
  "active_secret": "<secret-moi-toi-thieu-32-ky-tu-hex>",
  "previous_secret": "<secret-cu-dang-chuyen-tiep>",
  "admin_token": "<admin-token-moi>",
  "previous_admin_token": "<admin-token-cu>",
  "device_auth_token": ""
}
```

**Quy trình xoay khóa 2 bước không gián đoạn:**

1. **Bước 1 (chuyển tiếp):** Sinh khóa mới (`[Convert]::ToHexString((1..32 | ForEach-Object { Get-Random -Maximum 256 }))` hoặc `python -c "import secrets; print(secrets.token_hex(32))"`). Ghi đè `C:\TANPHAT-prod\secrets\device_gateway_secrets.json` với `previous_secret` = khóa cũ, `active_secret` = khóa mới (tương tự `admin_token`/`previous_admin_token`). Đợi 5–10 giây và bấm **Kiểm tra kết nối** trên giao diện TPD để xác nhận ký/xác thực thành công bằng khóa mới.
2. **Bước 2 (thu hồi khóa cũ):** Xóa giá trị `previous_secret` và `previous_admin_token` (để chuỗi rỗng `""`) rồi bấm **Kiểm tra kết nối** lần nữa.

---

## 5. Quy trình cấu hình SenseFace 7B và cắt chuyển từ ENTI

### 5.1. Điều kiện trước khi đổi cổng trên máy chấm công

- `tp-device-gateway` đang `healthy` (`127.0.0.1:8092/health` = `200`, `queue_depth = 0`).
- Trên `https://tpdholding.vn/app/cham-cong/nguon-du-lieu`, nguồn `Bộ nhận trực tiếp (SenseFace 7B)` (`id=4`) có `39/39` mã nhân viên đã ghép khớp và nút **Kiểm tra kết nối** báo thành công.
- **Giữ nguyên `Enti.exe` (`8081`) đang chạy** suốt giai đoạn xác nhận — không tắt hay gỡ ENTI trước khi đủ điều kiện ở Mục 5.3.
- Nguồn `device_gateway` đã được đặt `active_from_date = 2026-12-18` (hợp nhất bảo toàn với dữ liệu ENTI cùng ngày, không bao giờ xóa/ghi đè ngày cũ hay đơn điều chỉnh đã duyệt). **Không cần thao tác gì thêm trong Odoo trước khi đổi cổng máy.**

### 5.2. Các bước đổi cấu hình trực tiếp trên màn hình ZKTeco SenseFace 7B (`192.168.1.74`)

1. Trên máy chấm công, đăng nhập menu Quản trị (Admin).
2. Vào **Comm.** (`Giao tiếp`) → **Cloud Server Setting** (`Cài đặt máy chủ đám mây` / `ADMS`).
3. Ghi lại cấu hình cũ để sẵn sàng rollback:
   - `Server Mode`: `ADMS`
   - `Enable Domain Name`: `OFF`
   - `Server Address`: `192.168.1.162`
   - `Server Port`: `8081` *(cấu hình ENTI cũ)*
   - `Enable Proxy Server`: `OFF`
   - `HTTPS`: `OFF`
4. Chỉ thay đổi **duy nhất `Server Port`**:
   - `Server Address`: giữ nguyên `192.168.1.162`
   - `Server Port`: đổi `8081` → **`8091`**
   - `HTTPS`: giữ `OFF`
5. Lưu cấu hình. Trong vòng 5–10 giây, kiểm tra:
   - Biểu tượng kết nối server trên màn hình SenseFace 7B chuyển sang trạng thái kết nối.
   - Trên TPD (`Nguồn chấm công`) trạng thái máy chuyển từ `Chưa kết nối` → **`Đang kết nối`** và hiện thời điểm heartbeat mới nhất.
   - Chạy `docker logs --tail 20 tp-device-gateway` thấy `GET /iclock/cdata` / `GET /iclock/getrequest` từ `SN=8116244400150` trả `200`.

### 5.3. Kịch bản xác nhận bằng lượt quét mặt thật (bắt buộc trước khi tắt ENTI)

Có người vận hành đứng tại máy chấm công và mở đồng thời 2 màn hình TPD (`Tổng quan chấm công` và `Bảng công`, **không bấm F5**):

1. **Lượt quét mặt VÀO thật:** Ghi lại giờ hiển thị trên màn hình máy (`T0`), thời điểm `received_at` trên log gateway (`T1`), thời điểm bảng công & tổng quan tự cập nhật không cần F5 (`T2`) và trạng thái thanh realtime (`Đã nhận lượt chấm lúc HH:MM:SS` → `Đã cập nhật`). Ghi lại độ trễ `T2 - T0` và `T1 -> Odoo` (mục tiêu `gateway -> Odoo ≤ 5 giây`).
2. **Quét lại / chống trùng:** Quét mặt lặp lại hoặc để máy gửi lại cùng sự kiện và xác nhận không tạo phiên thừa, không tăng số lượt giả.
3. **Lượt quét mặt RA thật:** Thực hiện ít nhất 1 lượt ra thật (có thể vào cuối buổi hoặc tài khoản test vận hành đã ghép mã) và đối chiếu: màn hình máy ↔ log gateway ↔ bảng `tp_su_kien_cham_cong` ↔ `Bảng công` ↔ `Tổng quan chấm công` ↔ `Chấm công của tôi`.
4. **Đối chiếu an toàn dữ liệu cũ:** Xác nhận dữ liệu các ngày trước ngày cắt chuyển không đổi và các đơn điều chỉnh công đã duyệt / ngày `clear_day` / ghi chú thủ công không bị ghi đè.

**Chỉ tắt/gỡ ENTI (`8081`) sau khi đạt đủ cả 7 tiêu chí:**

- [ ] Máy SenseFace 7B gửi được sự kiện đến `tp-device-gateway` (`192.168.1.162:8091`).
- [ ] Gateway nhận và trả ACK ADMS hợp lệ (`OK: N`).
- [ ] Odoo lưu được sự kiện và cập nhật đúng bảng công / tổng quan / chấm công của tôi.
- [ ] Giao diện tự cập nhật realtime không cần F5 và giữ nguyên bộ lọc/ngày đang chọn.
- [ ] Đã kiểm chứng không mất sự kiện khi Odoo tạm ngắt (đã chứng minh trên DEV; kiểm tra thêm nếu cần).
- [ ] Không phát sinh bản ghi trùng lặp.
- [ ] Đã xác nhận tối thiểu **1 lượt vào thật** và **1 lượt ra thật** bằng quét mặt có người vận hành đối chiếu thời gian.

Sau khi đạt đủ 7 tiêu chí và quyết định ngưng ENTI: vào TPD → **Nguồn chấm công**, tắt **Đồng bộ trực tiếp (`live_enabled`)** của nguồn `ENTI` (`id=3`), sau đó mới dừng dịch vụ ENTI trên PAC-PC.

---

## 6. Quy trình Rollback

### 6.1. Rollback vận hành tức thì về ENTI (giữ nguyên 100% dữ liệu đã phát sinh)

Nếu có sự cố trong giai đoạn xác nhận:

1. **Đưa máy SenseFace 7B về cấu hình ENTI cũ:**
   - `Server Address`: `192.168.1.162`
   - `Server Port`: **`8081`**
   - `HTTPS`: `OFF`
2. **Kiểm tra ENTI đang hoạt động:** `Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8081/api/healthz` phải trả `200`.
3. **Trên TPD (`https://tpdholding.vn/app/cham-cong/nguon-du-lieu`):**
   - Bấm **Tạm khóa nhận** trên nguồn `Bộ nhận trực tiếp (SenseFace 7B)` (`id=4`) hoặc tắt `live_enabled` của nguồn `id=4`.
   - Đảm bảo nguồn `ENTI` (`id=3`) đang bật `live_enabled = True` và cron ENTI hoạt động bình thường.
4. **Bảo toàn dữ liệu:**
   - **Giữ nguyên** mọi dữ liệu chấm công đã nhận trong ngày.
   - **Tuyệt đối không restore database Production** trước khi đối soát toàn bộ dữ liệu nghiệp vụ mới phát sinh kể từ thời điểm backup (`2026-12-18 14:17:22`).

### 6.2. Rollback tầng ứng dụng / Docker (nếu cần lùi bản phát hành Odoo)

- Lùi image Odoo về bản ngay trước đó (`rel-20261216-003`):

  ```powershell
  powershell -ExecutionPolicy Bypass -File C:\Projects\TANPHAT-ONE\scripts\tp_env_ctl.ps1 rollback -Target prod -Mode app -ToRelease rel-20261216-003
  ```

- Dừng riêng container gateway nếu cần (không ảnh hưởng `tp-prod-odoo`, `tp-postgres`, `tp-9router` hay `Enti.exe`):

  ```powershell
  docker stop tp-device-gateway
  ```

- Backup Production đã xác thực SHA-256 + TOC trước nâng cấp `rel-20261218-001`:
  - Thư mục: `C:\TANPHAT-backups\prod-env\20261218T141722`
  - `dump_bytes`: `10,938,073` B | `toc_lines`: `17,801`
  - `dump_sha256`: `64996CB3DBBBF3AA3623B0FDABB7634BB82E99FF36D09250013FD56F008B4119`
  - `filestore_sha256`: `382FDD172B7DAAAA5C28A5C5C7DB86F2CC955FB8351B0BCCC9A5A1F18515BBDB`
  - Bản sao dự phòng `docker-compose.yml` trước khi thêm `device-gateway`: `C:\TANPHAT-prod\docker-compose.yml.bak-20261218`.

---

## 7. Kết quả kiểm thử thực tế đã ghi nhận (18/12/2026)

| Hạng mục kiểm thử | Môi trường | Kết quả thực tế |
|---|---|---|
| Unit test `tp-device-gateway` (`services/tp_device_gateway/tests`) | Local Python | **9/9 PASS** (ADMS parser, chống trùng 3 tầng, từ chối ảnh/sinh trắc, allowlist IP/SN, giới hạn kích thước/rate limit, cách ly cổng, hàng đợi SQLite khi Odoo mất kết nối & gửi bù, tạm khóa trả 503, xoay khóa nóng không cần restart, che dữ liệu log, xác thực HMAC admin) |
| Kiểm tra tĩnh `tp_hr_attendance` (`py_compile`, XML, `node --check`, `sass`, `git diff --check`) | Local | **PASS toàn bộ** (0 lỗi) |
| Odoo automated tests (`tp_device_gateway` + hồi quy `TestEntiProjection`) | DEV/REVIEW (`tp_tanphat_review`, `433aba10`) | **15/15 PASS** (`0 failed, 0 error(s)`): sự kiện vào/ra, gửi lại chống trùng, sai mã → `pending_map`, thời gian sai, đồng thời, ưu tiên `correction` đã duyệt / `clear_day` / `manual_note`, qua ngày mới, phát Odoo Bus `tp_hr_attendance/updated`, phân quyền 4 vai trò (Admin tối cao / Admin hệ thống / Admin phân quyền / Nhân viên), chặn SSRF IP public & `169.254.169.254` |
| Simulator E2E HTTP sống (`tp-dev-device-gateway` → `tp-dev-odoo`) | DEV/REVIEW | **ALL PASS:** Handshake (`ATTPHOTOStamp=None`) PASS; độ trễ lượt VÀO **`126 ms`**; độ trễ lượt RA **`68 ms`** (mục tiêu `≤ 5,000 ms`); gửi trùng 2 lần trả `OK: 2` (`session_count=1`, 0 duplicate); mã lạ `9998` → `pending_map` (0 ngày công giả); header `CF-Connecting-IP` public → **`403`**; admin RPC (`test_connection`, `toggle_intake`, `fetch_logs`) PASS |
| Mất kết nối Odoo & tự gửi bù (`docker stop tp-dev-odoo` → push → `docker start tp-dev-odoo`) | DEV/REVIEW | **PASS:** Sự kiện giữ bền trong SQLite WAL (`queue_depth=1`); ngay khi Odoo bật lại, bộ nhận tự động xả hàng đợi trong **`0.02 giây`**, cập nhật giờ ra `17:52`, mất `0` sự kiện |
| Phát hành Production song song (`rel-20261218-001 / 1a0eeec8`) | Production (`https://tpdholding.vn`) | **PASS:** Backup `20261218T141722` xác thực; `tp_hr_attendance 20.0.5.3.0 → 20.0.5.4.0` (`16.08s`, `0` lỗi); `PROD_ASSETS_OK 2`; `/web/health` `200`, `/dang-nhap` `200`; `/tp/internal/device-gateway/ingest` qua Cloudflare → **`403`**; `127.0.0.1:8092/health` `200`; SN lạ `FAKE-SN-999` → **`403`**; máy khác trong LAN (`192.168.1.55`) nối `192.168.1.162:8091` → **BLOCKED**; ghép đủ **`39/39` mã nhân viên**; `tp_gateway_test_connection` `ok=True`; heartbeat 30s (`22–28 ms`); dữ liệu gốc bảo toàn nguyên vẹn (`hr_employee 52→52`, `att_day 1871→1871`, `att_session 929→929`, `enti_day 1872→1872`); ENTI (`8081`), `tp-postgres`, `tp-9router`, laptop `9router` (`20128`) giữ nguyên |
| **Xác nhận lượt quét mặt thật trên SenseFace 7B (`192.168.1.74` → `:8091`)** | Production | **CHƯA THỰC HIỆN** — đang chờ người vận hành đổi cổng `8081 → 8091` trên máy chấm công và ghi nhận giờ quét mặt thật (vào + ra) theo Mục 5.2–5.3 |

---

## 8. Hàng đợi lệnh hai chiều, quản lý khuôn mặt & Rollback an toàn (`rel-20261218-005`)

### 8.1. Route bổ sung trên `tp-device-gateway:rel-20261218-005`
- **LAN thiết bị (`192.168.1.162:8091`):**
  - `GET /iclock/getrequest`: trả lệnh tiếp theo dạng `C:<cmd_id>:<command_text>\r\n` theo thứ tự FIFO trên từng `(device_serial, pin)`; chỉ cấp URL ảnh tạm thời ngay tại thời điểm máy đến lấy lệnh.
  - `GET /iclock/photo/<token>?SN=<serial>`: phục vụ ảnh JPEG `480×640` dùng một lần (hạn `120s`, khóa đúng IP thiết bị + đúng SN, `Cache-Control: no-store`, không public ra Internet).
  - `POST /iclock/querydata`: nhận kết quả đọc lại `USER` / `BIODATA` từ thiết bị, cập nhật `device_snapshots` (chỉ metadata, **tuyệt đối không ghi chuỗi `Tmp` sinh trắc vào log**).
  - `POST /iclock/devicecmd`: nhận ACK `ID=<cmd_id>&Return=<code>&CMD=...`, gắn trực tiếp `pin_snapshot` và đẩy callback ký HMAC-SHA256 về `POST /tp/internal/device-gateway/command-result` và `/device-data` trên `tp-prod-odoo` (chống race condition bằng điều kiện lạc quan `status + attempts + acked_at + updated_at` và xóa ngay `pending_photo_b64` khi kết thúc).
- **Nội bộ quản trị (`127.0.0.1:8092` / `tanphat-prod-net:8092`):** `POST /internal/commands`, `GET /internal/commands`, `GET /internal/capabilities` (bắt buộc HMAC-SHA256).

### 8.2. Lưu ý Rollback bắt buộc với hàng đợi lệnh khuôn mặt
- **Trước mọi thao tác rollback Odoo hoặc Gateway**, phải hủy các lệnh khuôn mặt đang chờ trong SQLite để không phát lại lệnh thêm/xóa khuôn mặt cũ:
  ```powershell
  docker exec tp-device-gateway python3 -c "import sqlite3; c=sqlite3.connect('/data/gateway_queue.db'); c.execute(\"UPDATE device_commands SET status='cancelled', pending_photo_b64='' WHERE status IN ('queued','sent')\"); c.commit()"
  ```
- Backup Production ngay trước `rel-20261218-005`: `C:\TANPHAT-backups\prod-env\20261218T170224` (`dump_sha256=03C397E3…0AB5953`, `filestore_sha256=29C5FAC0…37178F1`).
- Backup ENTI & cấu hình `PAC-PC`: `C:\TANPHAT-backups\enti-retire-20261218\`.
- Bảng capability thực nghiệm SenseFace 7B (`ZAM70-NF70VA-Ver3.0.5`) và ma trận phân quyền 3 nhóm Admin xem đầy đủ tại [FACE_DATA_AND_ENTI_RETIREMENT_001_ACCEPTANCE.md](../demo/FACE_DATA_AND_ENTI_RETIREMENT_001_ACCEPTANCE.md).

## 9. Nhật ký xác nhận quét mặt vật lý cho ảnh đăng ký từ TPD (điền khi thực hiện tại văn phòng)

| Hạng mục | Lượt VÀO thật | Lượt RA thật | Quét mặt sau khi tải ảnh từ TPD |
|---|---|---|---|
| Thời gian trên màn hình SenseFace 7B (`T0`) | Đã ghi nhận sự kiện thật trên Production (`tp_su_kien_cham_cong_tho=13`) | Đã ghi nhận sự kiện thật | *(chờ người thử nghiệm đứng trước máy)* |
| Thời gian `received_at` trên `tp-device-gateway` (`T1`) | Đã nhận qua `192.168.1.162:8091` khi ENTI đã tắt | Đã nhận qua `:8091` | *(chờ đo)* |
| Xác minh mẫu `BIODATA v40.1` từ máy | `38/39` hồ sơ đã xác nhận + giữ nguyên `48/48` mặt trên máy | `0` bản ghi trùng | Đã xác minh trích xuất `BIODATA 40.1` với `PIN=99901`; chờ quét người thật |
| Người vận hành xác nhận | Đã kiểm chứng hệ thống khi ENTI tắt | Đã kiểm chứng | *(chờ ký)* |
