export type StatusGroup = "needs_staff" | "waiting_on_customer" | "closed";

export type RequestListItem = {
  id: string;
  request_number: number;
  status: string;
  status_group: StatusGroup;
  status_reason: string | null;
  sender_external_id: string;
  sender_name: string | null;
  subject: string | null;
  has_text: boolean;
  received_at: string;
  last_message_at: string;
  message_count: number;
};

export const GROUP_NAMES: Record<StatusGroup, string> = {
  needs_staff: "Cần xử lý",
  waiting_on_customer: "Chờ khách hàng",
  closed: "Đã đóng",
};

/** The 14 statuses agreed on 21 Nov (#38). */
export const STATUS_NAMES: Record<string, string> = {
  new: "Mới",
  no_text: "Không có nội dung",
  unknown_sender: "Người gửi lạ",
  not_labelled: "Chưa phân loại",
  not_authorised: "Không có quyền",
  needs_review: "Cần xem lại",
  ai_draft_ready: "Có bản nháp AI",
  needs_info: "Cần thêm thông tin",
  waiting_for_reply: "Chờ phản hồi",
  sent: "Đã gửi",
  handled_manually: "Xử lý thủ công",
  closed_no_reply: "Đóng, không phản hồi",
  forwarded: "Đã chuyển tiếp",
  closed: "Đã đóng",
};

export const GROUP_COLORS: Record<StatusGroup, string> = {
  needs_staff: "orange",
  waiting_on_customer: "blue",
  closed: "default",
};

export function formatDateTime(value: string): string {
  return new Date(value).toLocaleString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}
