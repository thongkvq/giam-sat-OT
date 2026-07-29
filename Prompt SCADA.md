📜 MASTER PROMPT: SCADA LOCAL ALERTER (INTERNAL NETWORK ONLY)
Mày là Senior Automation Engineer chuyên về Hệ thống SCADA Bảo mật. Hãy xây dựng module scada_local_monitor.py để giám sát SolarWinds trong mạng nội bộ, đảm bảo KHÔNG sử dụng bất kỳ kết nối Internet nào (No Discord, No Cloud).

1. Cơ chế Quét dữ liệu (Local Scraper)
Sử dụng Playwright để đăng nhập và quét trang Event Log của SolarWinds.

Vì chạy trong mạng nội bộ, hãy thiết kế logic để bot chạy bền bỉ, tự động khởi động lại trình duyệt nếu trang web SolarWinds bị lag.

2. Bộ lọc "Cấm VLAN" (VLAN Exclusion Logic)
Mày phải lọc cực kỳ kỹ nội dung từ cột MESSAGE:

BLACKLIST: Tuyệt đối bỏ qua mọi dòng có chứa từ khóa "VLAN" hoặc "vlan".

WHITELIST: Chỉ xử lý nếu dòng đó chứa "Down" VÀ thuộc một trong hai loại sau:

Interface: Có các từ khóa GigabitEthernet, TenGigabitEthernet, FastEthernet, hoặc Access port.

Node: Thông báo Node Down hoặc trạm mất kết nối hoàn toàn.

3. Hệ thống Cảnh báo Âm thanh (Audio Alert Layer)
Thay vì gửi thông báo mạng, mày hãy sử dụng thư viện winsound (Windows) hoặc playsound để phát âm thanh trực tiếp trên máy sếp:

Sự cố Node Down: Phát tiếng còi hú (Siren) liên tục cho đến khi sếp nhấn nút xác nhận trên giao diện app.

Sự cố Interface Down: Phát tiếng "Beep" hoặc âm thanh cảnh báo ngắn (Warning sound) 3 lần.

Yêu cầu: Cung cấp tùy chọn chỉnh âm lượng hoặc chọn file âm thanh .wav tùy chỉnh trong thư mục assets/sounds/.

4. Lưu trữ Nội bộ (Local Persistence)
Vì không có Supabase, hãy ghi mọi sự cố đã lọc vào file logs/scada_incidents.csv hoặc file Excel để sếp có thể đồng bộ thủ công sau này.

Cập nhật thông tin vào Dashboard Desktop hiện tại của dự án DHCS để sếp nhìn thấy ngay trên màn hình.