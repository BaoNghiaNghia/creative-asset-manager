# Picked · Đối chiếu hình in

Trong Tổng quan của Picked, mở nút dưới bộ ảnh của đúng phôi. Số ảnh nội bộ và số vị trí là hai thông tin độc lập. Bộ 10 ảnh vẫn dùng cùng thiết kế Main. Tỉ lệ vị trí chỉ tính vị trí đã chọn so với các vị trí đã tách. Nút màu vàng cần đối chiếu, màu xanh đã qua kiểm tra. Quyền đọc cho phép xem, quyền quản lý cho phép tạm giữ hoặc xác nhận.

1. So Main với file gốc. Bấm ảnh để phóng to, đổi nền để đọc mực trắng. Kiểm tra cả dòng cong, nét nhỏ, kích thước, vị trí, màu và nhãn cổ. Kiểm tra tự động so vùng mực với phôi chuẩn và đánh dấu nguy cơ cắt hình hoặc thiếu tương phản. Không có bước OCR tự kết luận đúng chữ.
2. Đối chiếu bản bán với xưởng. Chọn đúng file cùng nhóm và biến thể, không gộp chỉ vì cùng listing. Nếu Main sai, vị trí chưa rõ, hoặc cần đổi phía in của Main, chọn **Tạm giữ bộ ảnh**. Không thêm ảnh cuối để thay Main. Lần duyệt phải làm lại khi nguồn, Main, phôi, bộ ảnh, bảng màu hoặc danh sách thiết kế thay đổi.
3. Với Main lưng hoặc nhiều vị trí, chọn từng ảnh thật vuông của cùng áo và màu. Đặt mặt trước trước tiên, kể cả khi trơn, sau đó là lưng và tay nếu có. Lưu file theo phiên bản trên máy trước khi đóng. CAM lưu mã SHA-256, lựa chọn, người duyệt và thời điểm. Không lưu file ảnh thật trên máy chủ hoặc tự gửi chúng sang SMS.
4. Khi đã xác nhận đủ, worker có thể làm tiếp. Video mới vẫn cần đủ 10 ảnh đúng bộ. Với bộ cần ảnh riêng, dừng gửi mockup tự động để quản lý chọn ảnh thật thủ công. Với bộ đủ điều kiện gửi bản nháp mới, chuyển ảnh đồ họa số 3 ra sau 9 ảnh đề xuất, giữ 7 màu theo file. Lượt gửi đang dở giữ thứ tự cũ. Đọc lại kết quả từng đợt. Không tự đăng TikTok hoặc thay ảnh đang bán.

## Cần đối chiếu trước

- I2628 · kiểm tra dòng IRON SHARPENS IRON trên bản xưởng, Main và ảnh/video liên quan.
- I2568 · xác nhận có in thêm phần trích dẫn ở lưng.
- I2711 · xác nhận kích thước, vị trí logo ngực trái. Không tự đổi thành hình lớn chính giữa.

## Vận hành

Áp dụng cho luồng Picked production. Trạng thái và mã bằng chứng nằm trong JSON của kế hoạch hiện hữu, nhật ký dùng sự kiện picked_print_review. Không cần đổi schema, thêm thư viện hoặc cấp thông tin đăng nhập. Không cập nhật hàng loạt bộ cũ. Bộ thiếu bằng chứng phải chờ người kiểm tra nên hàng đợi có thể tăng.

Kiểm tra sau phát hành bằng version, build-info, live, ready, các worker và production-ui-smoke. Khi cần hoàn tác, dùng chế độ rollback của deploy-cam-frontend.sh và cam-rebuild-backend.sh, giữ nhật ký và dữ liệu. Bản cũ không áp dụng kiểm tra mới, cần kiểm soát hàng đợi trước khi cho chạy tiếp.

## Bản nháp đa vị trí · worker 07 · phiên bản 2

Chọn đúng phôi và các hình cùng áo trong Picked. Tạo Main riêng và kiểm tra tất cả vị trí trước khi duyệt tạo tiếp 9 ảnh. Giữ bộ gốc, SMS và video riêng. Với bản thử hai mặt, lệnh vận hành picked_multi_print xem trước đúng một cặp trước/lưng cùng nhóm. Chỉ gửi Main khi phiên bản xem trước còn khớp và chưa có nháp.

Worker xác nhận bắt đầu trước khi gửi, báo hoạt động mỗi phút và chỉ gửi kết quả có PASS đúng số ảnh. CAM kiểm tra mã băm đã khai báo trước khi lưu. Mất liên lạc 5 phút hoặc vượt 30 phút sẽ làm mã nhận việc cũ hết hiệu lực. Lần hỏi việc tiếp theo chỉ tự nhận lại khi chưa xác nhận bắt đầu. Nếu đã gửi, kiểm tra kết quả trên máy trước khi dùng Thử lại. Khi tệp đã ghi xong nhưng giao dịch bị gián đoạn, CAM chỉ nhận lại tệp khớp mã băm đã duyệt. Khi HOLD hoặc thiếu kết luận, kiểm tra bản in trước khi thử lại.

Không đổi schema, thư viện, tài khoản hoặc quyền. Khi hoàn tác, dừng nhận nháp, kiểm tra các lượt đang chạy, hoàn tác backend và khôi phục mô-đun nháp cũ trên máy 2, sau đó khởi động lại riêng worker 07 khi rảnh. Không chạy đồng thời hai phiên bản cho cùng một lượt.
