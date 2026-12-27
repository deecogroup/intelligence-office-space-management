/**
 * Visual fix guides (DC-85). Each guide is a few short steps; every step names the part of
 * the screen to use (`where`), which the panel draws as a small mock of that control.
 * Text is fixed here, never AI text, and exists in English and Vietnamese.
 *
 * Guides are keyed by the backend check `key` and `level` (`vehicle:block`), or by a
 * frontend warning id (`warn:...`) or a missing-detail field (`missing:plate`).
 */

export type Lang = "en" | "vi";
export type Text = Record<Lang, string>;

/** The kind of control a step points at; the panel draws a mock of it. */
export type Where = "dropdown" | "input" | "date" | "button" | "checkbox" | "email" | "none";

export type Step = { where: Where; label: Text; text: Text };

export type Guide = {
  id: string;
  title: Text;
  /** One line: why this shows up. */
  why: Text;
  steps: Step[];
  /** The page area to scroll to and flash, matched on `aria-label`. */
  target?: string;
};

const t = (en: string, vi: string): Text => ({ en, vi });

export const GUIDES: Record<string, Guide> = {
  "vehicle:block": {
    id: "vehicle:block",
    title: t("No vehicle chosen", "Chưa chọn phương tiện"),
    why: t(
      "The email has no plate, so code cannot tell which vehicle gets the space.",
      "Email không có biển số nên hệ thống không biết cấp chỗ cho xe nào.",
    ),
    target: "Checks before approving",
    steps: [
      {
        where: "dropdown",
        label: t("Pick the vehicle", "Chọn phương tiện"),
        text: t(
          "Open the list and choose the company's vehicle if you know it.",
          "Mở danh sách và chọn xe của công ty nếu bạn đã biết.",
        ),
      },
      {
        where: "email",
        label: t("Not sure? Ask", "Chưa rõ? Hỏi lại"),
        text: t(
          "Leave it empty. The reply to the customer asks for the plate.",
          "Để trống. Thư trả lời sẽ hỏi khách biển số xe.",
        ),
      },
      {
        where: "button",
        label: t("Approve", "Duyệt"),
        text: t(
          "Approve turns on once the check shows a green tick.",
          "Nút Duyệt sáng lên khi mục kiểm tra có dấu tick xanh.",
        ),
      },
    ],
  },
  "missing:plate": {
    id: "missing:plate",
    title: t("Plate missing", "Thiếu biển số"),
    why: t(
      "The customer did not write the plate in the email.",
      "Khách chưa ghi biển số trong email.",
    ),
    steps: [
      {
        where: "email",
        label: t("Send the reply", "Gửi thư trả lời"),
        text: t(
          "The draft already asks the customer for the plate. Send it.",
          "Bản nháp đã hỏi khách biển số. Hãy gửi đi.",
        ),
      },
      {
        where: "dropdown",
        label: t("Or pick the vehicle", "Hoặc chọn xe"),
        text: t(
          "If the vehicle is already in Ops Hub, pick it from the list instead.",
          "Nếu xe đã có trong Ops Hub, hãy chọn xe từ danh sách.",
        ),
      },
    ],
  },
  "missing:vehicle_model": {
    id: "missing:vehicle_model",
    title: t("Brand and model missing", "Thiếu hãng và dòng xe"),
    why: t(
      "Not needed to approve. It only helps the front desk.",
      "Không bắt buộc để duyệt, chỉ giúp lễ tân nhận diện xe.",
    ),
    steps: [
      {
        where: "input",
        label: t("Type it", "Nhập"),
        text: t(
          "Add the brand and model in the vehicle form if you know it.",
          "Nhập hãng và dòng xe trong biểu mẫu xe nếu bạn biết.",
        ),
      },
      {
        where: "button",
        label: t("Approve anyway", "Vẫn duyệt"),
        text: t("You can approve without it.", "Bạn có thể duyệt mà không cần."),
      },
    ],
  },
  "missing:start_date": {
    id: "missing:start_date",
    title: t("Start date missing", "Thiếu ngày bắt đầu"),
    why: t(
      "No date in the email, so the earliest possible date is used.",
      "Email không có ngày nên hệ thống dùng ngày sớm nhất có thể.",
    ),
    target: "Checks before approving",
    steps: [
      {
        where: "date",
        label: t("Check the date", "Kiểm tra ngày"),
        text: t(
          "The date box shows the earliest possible day. Change it if the customer wants another.",
          "Ô ngày hiện ngày sớm nhất. Đổi nếu khách muốn ngày khác.",
        ),
      },
      {
        where: "button",
        label: t("Approve", "Duyệt"),
        text: t(
          // DC-41 (one reply): approving sends the customer no email.
          "Approve. No email is sent: the first reply already told the customer.",
          "Duyệt. Hệ thống không gửi email: thư trả lời đầu tiên đã báo cho khách.",
        ),
      },
    ],
  },
  "missing:vehicle_owner": {
    id: "missing:vehicle_owner",
    title: t("Vehicle owner missing", "Thiếu tên chủ xe"),
    why: t(
      "The email does not say whose vehicle it is.",
      "Email không nói xe của ai.",
    ),
    steps: [
      {
        where: "email",
        label: t("Send the reply", "Gửi thư trả lời"),
        text: t(
          "The draft already asks the customer for the owner's name. Send it.",
          "Bản nháp đã hỏi khách tên chủ xe. Hãy gửi đi.",
        ),
      },
      {
        where: "checkbox",
        label: t("Check before approving", "Kiểm tra trước khi duyệt"),
        text: t(
          "When the customer answers, the detail fills in. Read the checks, then approve.",
          "Khi khách trả lời, thông tin sẽ tự điền. Xem các mục kiểm tra rồi duyệt.",
        ),
      },
    ],
  },
  "missing:owner_email": {
    id: "missing:owner_email",
    title: t("Owner's email missing", "Thiếu email chủ xe"),
    why: t(
      "The vehicle is not the sender's own, and the owner's email is not in the email.",
      "Xe không phải của người gửi và email không có địa chỉ email của chủ xe.",
    ),
    steps: [
      {
        where: "email",
        label: t("Send the reply", "Gửi thư trả lời"),
        text: t(
          "The draft already asks the customer for the owner's email address. Send it.",
          "Bản nháp đã hỏi khách địa chỉ email của chủ xe. Hãy gửi đi.",
        ),
      },
      {
        where: "checkbox",
        label: t("Check before approving", "Kiểm tra trước khi duyệt"),
        text: t(
          "When the customer answers, the detail fills in. Read the checks, then approve.",
          "Khi khách trả lời, thông tin sẽ tự điền. Xem các mục kiểm tra rồi duyệt.",
        ),
      },
    ],
  },
  "missing:vehicle_type": {
    id: "missing:vehicle_type",
    title: t("Vehicle type missing", "Thiếu loại xe (ô tô, xe máy hay xe đạp)"),
    why: t(
      "The email does not say whether it is a car, a scooter or a bicycle.",
      "Email không nói là ô tô, xe máy hay xe đạp.",
    ),
    steps: [
      {
        where: "email",
        label: t("Send the reply", "Gửi thư trả lời"),
        text: t(
          "The draft already asks the customer whether it is a car, a scooter or a bicycle. Send it.",
          "Bản nháp đã hỏi khách là ô tô, xe máy hay xe đạp. Hãy gửi đi.",
        ),
      },
      {
        where: "checkbox",
        label: t("Check before approving", "Kiểm tra trước khi duyệt"),
        text: t(
          "When the customer answers, the detail fills in. Read the checks, then approve.",
          "Khi khách trả lời, thông tin sẽ tự điền. Xem các mục kiểm tra rồi duyệt.",
        ),
      },
    ],
  },
  "missing:end_date": {
    id: "missing:end_date",
    title: t("End date missing", "Thiếu ngày kết thúc"),
    why: t(
      "The email has no end date. Not needed: the space runs month by month until someone cancels.",
      "Email không có ngày kết thúc. Không bắt buộc: chỗ đỗ gia hạn theo tháng đến khi có người hủy.",
    ),
    steps: [
      {
        where: "email",
        label: t("Send the reply", "Gửi thư trả lời"),
        text: t(
          "Nothing is required here. Only ask the customer if the request is meant to end on a date.",
          "Không cần làm gì. Chỉ hỏi khách nếu yêu cầu có ngày kết thúc.",
        ),
      },
      {
        where: "checkbox",
        label: t("Check before approving", "Kiểm tra trước khi duyệt"),
        text: t(
          "When the customer answers, the detail fills in. Read the checks, then approve.",
          "Khi khách trả lời, thông tin sẽ tự điền. Xem các mục kiểm tra rồi duyệt.",
        ),
      },
    ],
  },
  "missing:notice_number": {
    id: "missing:notice_number",
    title: t("Notice number missing", "Thiếu số thông báo"),
    why: t(
      "A fee question needs the payment notice number.",
      "Câu hỏi về phí cần số thông báo thanh toán.",
    ),
    steps: [
      {
        where: "email",
        label: t("Send the reply", "Gửi thư trả lời"),
        text: t(
          "The draft already asks the customer for the notice number. Send it.",
          "Bản nháp đã hỏi khách số thông báo. Hãy gửi đi.",
        ),
      },
      {
        where: "checkbox",
        label: t("Check before approving", "Kiểm tra trước khi duyệt"),
        text: t(
          "When the customer answers, the detail fills in. Read the checks, then approve.",
          "Khi khách trả lời, thông tin sẽ tự điền. Xem các mục kiểm tra rồi duyệt.",
        ),
      },
    ],
  },
  "missing:vehicle_counts": {
    id: "missing:vehicle_counts",
    title: t("Number of vehicles missing", "Thiếu số lượng xe"),
    why: t(
      "The email does not say how many vehicles it is for.",
      "Email không nói số lượng xe.",
    ),
    steps: [
      {
        where: "email",
        label: t("Send the reply", "Gửi thư trả lời"),
        text: t(
          "The draft already asks the customer how many vehicles. Send it.",
          "Bản nháp đã hỏi khách số lượng xe. Hãy gửi đi.",
        ),
      },
      {
        where: "checkbox",
        label: t("Check before approving", "Kiểm tra trước khi duyệt"),
        text: t(
          "When the customer answers, the detail fills in. Read the checks, then approve.",
          "Khi khách trả lời, thông tin sẽ tự điền. Xem các mục kiểm tra rồi duyệt.",
        ),
      },
    ],
  },
  "details:note": {
    id: "details:note",
    title: t("Details missing in the email", "Email thiếu thông tin"),
    why: t(
      "A note, not a block. Approval is still possible.",
      "Chỉ là ghi chú, vẫn có thể duyệt.",
    ),
    steps: [
      {
        where: "checkbox",
        label: t("Read the red chips", "Xem các thẻ đỏ"),
        text: t(
          "Each red chip under the email is a detail the customer left out.",
          "Mỗi thẻ đỏ dưới email là thông tin khách chưa ghi.",
        ),
      },
      {
        where: "input",
        label: t("Fill what you know", "Điền thông tin đã biết"),
        text: t(
          "Fill in the ones you already know. Leave the rest for the customer.",
          "Điền những mục bạn đã biết, phần còn lại để khách bổ sung.",
        ),
      },
    ],
  },
  "start_date:confirm": {
    id: "start_date:confirm",
    title: t("Start date is too soon", "Ngày bắt đầu quá gần"),
    why: t(
      "BeBee needs a day to register the parking card.",
      "BeBee cần một ngày để đăng ký thẻ xe.",
    ),
    target: "Checks before approving",
    steps: [
      {
        where: "date",
        label: t("Move the date", "Đổi ngày"),
        text: t(
          "Pick a later start date, agreed with the customer.",
          "Chọn ngày bắt đầu muộn hơn, đã thống nhất với khách.",
        ),
      },
      {
        where: "checkbox",
        label: t("Or confirm", "Hoặc xác nhận"),
        text: t(
          "Tick 'Approve with this start date anyway' to keep it.",
          "Tick 'Approve with this start date anyway' để giữ nguyên.",
        ),
      },
    ],
  },
  "space:block": {
    id: "space:block",
    title: t("No free space", "Không còn chỗ trống"),
    why: t(
      "No space of this type is free from that date, in any zone.",
      "Không còn chỗ loại này từ ngày đó, ở khu nào cũng hết.",
    ),
    target: "Checks before approving",
    steps: [
      {
        where: "date",
        label: t("Pick a later date", "Chọn ngày muộn hơn"),
        text: t(
          "Try a later start date when a space frees up.",
          "Thử ngày bắt đầu muộn hơn khi có chỗ trống.",
        ),
      },
      {
        where: "button",
        label: t("Waitlist", "Danh sách chờ"),
        text: t(
          "Nothing free? Put the customer on the waitlist.",
          "Không còn chỗ? Đưa khách vào danh sách chờ.",
        ),
      },
    ],
  },
  "zone_full:block": {
    id: "zone_full:block",
    title: t("Zone full", "Khu đã hết chỗ"),
    why: t(
      "The zone you picked has no free space from that date; other zones do.",
      "Khu đã chọn không còn chỗ từ ngày đó; khu khác vẫn còn.",
    ),
    target: "Checks before approving",
    steps: [
      {
        where: "dropdown",
        label: t("Pick another zone", "Chọn khu khác"),
        text: t(
          "Choose Any zone, or a zone that shows free spaces. Code takes its first free space.",
          "Chọn Any zone, hoặc khu còn chỗ trống. Hệ thống tự lấy chỗ trống đầu tiên.",
        ),
      },
    ],
  },
  "space_limit:block": {
    id: "space_limit:block",
    title: t("Lease limit reached", "Đã hết hạn mức thuê"),
    why: t(
      "The company already uses every space its lease allows.",
      "Công ty đã dùng hết số chỗ trong hợp đồng thuê.",
    ),
    steps: [
      {
        where: "email",
        label: t("Tell the customer", "Báo khách"),
        text: t(
          "Explain the limit in the reply, or ask which vehicle to drop.",
          "Giải thích hạn mức trong thư, hoặc hỏi khách bỏ xe nào.",
        ),
      },
      {
        where: "button",
        label: t("Ops Hub · Companies", "Ops Hub · Công ty"),
        text: t(
          "If the lease was extended, update the company's spaces there.",
          "Nếu hợp đồng đã mở rộng, cập nhật số chỗ của công ty tại đây.",
        ),
      },
    ],
  },
  "card:block": {
    id: "card:block",
    title: t("No parking card", "Chưa có thẻ xe"),
    why: t(
      "No card in stock, or the code typed is not usable.",
      "Hết thẻ trong kho, hoặc mã đã nhập không dùng được.",
    ),
    target: "Parking card",
    steps: [
      {
        where: "input",
        label: t("Type the card code", "Nhập mã thẻ"),
        text: t(
          "Type the code the building issued.",
          "Nhập mã thẻ do tòa nhà cấp.",
        ),
      },
      {
        where: "button",
        label: t("Ops Hub · Cards", "Ops Hub · Thẻ"),
        text: t("Add new cards to stock there.", "Thêm thẻ mới vào kho tại đây."),
      },
    ],
  },
  "sender:block": {
    id: "sender:block",
    title: t("Sender cannot request", "Người gửi không có quyền"),
    why: t(
      "The sender is not a member of a company, or may not request spaces.",
      "Người gửi không thuộc công ty nào, hoặc không có quyền xin chỗ.",
    ),
    steps: [
      {
        where: "button",
        label: t("Ops Hub · Members", "Ops Hub · Thành viên"),
        text: t(
          "Add the sender as a member, or turn on their permission.",
          "Thêm người gửi làm thành viên, hoặc bật quyền cho họ.",
        ),
      },
      {
        where: "email",
        label: t("Reply", "Trả lời"),
        text: t(
          "Or ask an authorised person at the company to send the request.",
          "Hoặc nhờ người có quyền của công ty gửi yêu cầu.",
        ),
      },
    ],
  },
  "warn:no_vehicle": {
    id: "warn:no_vehicle",
    title: t("The email does not say which vehicle", "Email không nói rõ xe nào"),
    why: t(
      "It names neither the plate parked now nor the vehicle owner.",
      "Email không có biển số đang đỗ hay tên chủ xe.",
    ),
    target: "Change vehicle",
    steps: [
      {
        where: "dropdown",
        label: t("Vehicle to replace", "Xe cần thay"),
        text: t(
          "If you know the vehicle, choose it in this list.",
          "Nếu biết xe nào, hãy chọn trong danh sách này.",
        ),
      },
      {
        where: "email",
        label: t("Otherwise ask", "Nếu không, hỏi lại"),
        text: t(
          "Do nothing here. The reply asks the customer.",
          "Không cần làm gì ở đây. Thư trả lời sẽ hỏi khách.",
        ),
      },
    ],
  },
  // Adjust space (US-11) and Cancel space (US-12) on Review change.
  "adjust:no_vehicle": {
    id: "adjust:no_vehicle",
    title: t("The email does not say which vehicle", "Email không nói rõ xe nào"),
    why: t(
      "It names neither the plate parked now, the space number nor the vehicle owner.",
      "Email không có biển số đang đỗ, số chỗ hay tên chủ xe.",
    ),
    target: "Vehicle to adjust",
    steps: [
      {
        where: "dropdown",
        label: t("Vehicle to adjust", "Xe cần điều chỉnh"),
        text: t(
          "If you know the vehicle, choose it in this list.",
          "Nếu biết xe nào, hãy chọn trong danh sách này.",
        ),
      },
      {
        where: "email",
        label: t("Otherwise ask", "Nếu không, hỏi lại"),
        text: t(
          "Do nothing here. The reply asks the customer for the plate or the space number.",
          "Không cần làm gì ở đây. Thư trả lời sẽ hỏi khách biển số hoặc số chỗ.",
        ),
      },
    ],
  },
  "cancel:no_vehicle": {
    id: "cancel:no_vehicle",
    title: t("The email does not say which vehicle", "Email không nói rõ xe nào"),
    why: t(
      "It names neither the plate parked now, the space number nor the vehicle owner.",
      "Email không có biển số đang đỗ, số chỗ hay tên chủ xe.",
    ),
    target: "Vehicle whose space ends",
    steps: [
      {
        where: "dropdown",
        label: t("Vehicle whose space ends", "Xe kết thúc chỗ đỗ"),
        text: t(
          "If you know the vehicle, choose it in this list.",
          "Nếu biết xe nào, hãy chọn trong danh sách này.",
        ),
      },
      {
        where: "email",
        label: t("Otherwise ask", "Nếu không, hỏi lại"),
        text: t(
          "Do nothing here. The reply asks the customer for the plate or the space number.",
          "Không cần làm gì ở đây. Thư trả lời sẽ hỏi khách biển số hoặc số chỗ.",
        ),
      },
    ],
  },
  "warn:no_space_held": {
    id: "warn:no_space_held",
    title: t("The plate in the email holds no space", "Biển số trong email không có chỗ đỗ"),
    why: t(
      "The vehicle is in Directory, but it has no current allocation to change.",
      "Xe có trong Danh bạ nhưng hiện không có chỗ đỗ nào để thay đổi.",
    ),
    steps: [
      {
        where: "dropdown",
        label: t("Choose the vehicle", "Chọn xe"),
        text: t(
          "If you know which of the company's vehicles the customer means, choose it in the list.",
          "Nếu biết khách muốn nói xe nào của công ty, hãy chọn trong danh sách.",
        ),
      },
      {
        where: "email",
        label: t("Otherwise ask", "Nếu không, hỏi lại"),
        text: t(
          "The reply tells the customer and asks for the plate that holds the space. Send it.",
          "Thư trả lời đã báo khách và hỏi biển số đang giữ chỗ. Hãy gửi đi.",
        ),
      },
    ],
  },
  "adjust:no_date": {
    id: "adjust:no_date",
    title: t("Effective date missing", "Thiếu ngày hiệu lực"),
    why: t(
      "The email does not say from which day the vehicle moves to the new space.",
      "Email không nói xe chuyển sang chỗ mới từ ngày nào.",
    ),
    target: "Effective date",
    steps: [
      {
        where: "date",
        label: t("Effective date", "Ngày hiệu lực"),
        text: t(
          "If the customer told you the day, enter it here. The free spaces then load.",
          "Nếu khách đã báo ngày, hãy nhập vào đây. Danh sách chỗ trống sẽ hiện ra.",
        ),
      },
      {
        where: "email",
        label: t("Otherwise ask", "Nếu không, hỏi lại"),
        text: t(
          "The reply asks the customer for the start date. Send it.",
          "Thư trả lời đã hỏi khách ngày bắt đầu. Hãy gửi đi.",
        ),
      },
    ],
  },
  "adjust:no_free_space": {
    id: "adjust:no_free_space",
    title: t("No space of the new type is free", "Không còn chỗ trống loại mới"),
    why: t(
      "Every space of that type is taken from the effective date.",
      "Mọi chỗ loại đó đều đã có người từ ngày hiệu lực.",
    ),
    target: "Effective date",
    steps: [
      {
        where: "date",
        label: t("Try a later date", "Thử ngày muộn hơn"),
        text: t(
          "A space may free up later. Agree the date with the customer first.",
          "Có thể sẽ có chỗ trống sau. Hãy thống nhất ngày với khách trước.",
        ),
      },
      {
        where: "button",
        label: t("Join the queue", "Vào danh sách chờ"),
        text: t(
          "Or put the customer in the queue. They keep the current space until one is free.",
          "Hoặc đưa khách vào danh sách chờ. Khách giữ chỗ hiện tại đến khi có chỗ trống.",
        ),
      },
    ],
  },
  "adjust:new_vehicle": {
    id: "adjust:new_vehicle",
    title: t("No vehicle of the new type", "Chưa có xe loại mới"),
    why: t(
      "A car moves onto a car space only. The holder has no vehicle of the new type in Directory.",
      "Ô tô chỉ đỗ ở chỗ ô tô. Chủ xe chưa có xe loại mới trong Danh bạ.",
    ),
    target: "New vehicle plate",
    steps: [
      {
        where: "input",
        label: t("Plate and model", "Biển số và dòng xe"),
        text: t(
          "Enter the new vehicle's plate and make and model. Approving adds it to Directory.",
          "Nhập biển số, hãng và dòng xe mới. Khi duyệt, xe được thêm vào Danh bạ.",
        ),
      },
      {
        where: "email",
        label: t("Not in the email? Ask", "Email không có? Hỏi lại"),
        text: t(
          "The reply asks the customer for the plate and the make and model. Send it.",
          "Thư trả lời đã hỏi khách biển số, hãng và dòng xe. Hãy gửi đi.",
        ),
      },
    ],
  },
  "cancel:no_end_date": {
    id: "cancel:no_end_date",
    title: t("Last day of use missing", "Thiếu ngày sử dụng cuối"),
    why: t(
      "A cancel needs the last day the vehicle parks. The email does not give it.",
      "Hủy chỗ cần ngày cuối xe còn đỗ. Email không có ngày này.",
    ),
    target: "Last day of use",
    steps: [
      {
        where: "date",
        label: t("Last day of use", "Ngày sử dụng cuối"),
        text: t(
          "If the customer told you the day, enter it here.",
          "Nếu khách đã báo ngày, hãy nhập vào đây.",
        ),
      },
      {
        where: "email",
        label: t("Otherwise ask", "Nếu không, hỏi lại"),
        text: t(
          "The reply asks the customer for the last day. Send it.",
          "Thư trả lời đã hỏi khách ngày cuối. Hãy gửi đi.",
        ),
      },
    ],
  },
  "cancel:past_end": {
    id: "cancel:past_end",
    title: t("The last day of use has passed", "Ngày sử dụng cuối đã qua"),
    why: t(
      "A last day in the past changes fees already charged, so it needs a reason.",
      "Ngày cuối trong quá khứ làm thay đổi phí đã tính, nên cần lý do.",
    ),
    target: "Reason for a past last day",
    steps: [
      {
        where: "input",
        label: t("Give a reason", "Nhập lý do"),
        text: t(
          "Write why the space ends on a past day, for example the customer left last week.",
          "Ghi lý do chỗ đỗ kết thúc vào ngày đã qua, ví dụ khách đã rời đi tuần trước.",
        ),
      },
      {
        where: "date",
        label: t("Or change the day", "Hoặc đổi ngày"),
        text: t(
          "If the day is a mistake, pick today or a later day.",
          "Nếu ngày bị nhầm, hãy chọn hôm nay hoặc ngày sau.",
        ),
      },
    ],
  },
  "cancel:refused": {
    id: "cancel:refused",
    title: t("This cancel cannot be saved", "Không thể lưu việc hủy này"),
    why: t(
      "The check refused the vehicle or the last day. The message says why.",
      "Hệ thống từ chối xe hoặc ngày cuối. Thông báo nêu lý do.",
    ),
    target: "Last day of use",
    steps: [
      {
        where: "date",
        label: t("Change the day", "Đổi ngày"),
        text: t(
          "A last day before the space starts is refused. Pick a day within the allocation.",
          "Ngày cuối trước ngày bắt đầu sẽ bị từ chối. Hãy chọn ngày trong thời gian đăng ký.",
        ),
      },
      {
        where: "dropdown",
        label: t("Or another vehicle", "Hoặc xe khác"),
        text: t(
          "Check the vehicle is the company's and still holds the space.",
          "Kiểm tra xe thuộc công ty và vẫn đang giữ chỗ.",
        ),
      },
    ],
  },
  "warn:duplicate_plates": {
    id: "warn:duplicate_plates",
    title: t("Same plate on two vehicles", "Hai xe cùng một biển số"),
    why: t(
      "Approval waits until the plates are corrected.",
      "Việc duyệt chờ đến khi biển số được sửa.",
    ),
    steps: [
      {
        where: "email",
        label: t("Send the draft", "Gửi bản nháp"),
        text: t(
          "The draft asks the customer to check each plate.",
          "Bản nháp đã nhờ khách kiểm tra từng biển số.",
        ),
      },
      {
        where: "input",
        label: t("Wait for the answer", "Chờ khách trả lời"),
        text: t(
          "When the customer answers, the request continues by itself.",
          "Khi khách trả lời, yêu cầu sẽ tự tiếp tục.",
        ),
      },
    ],
  },
};

/**
 * Words that point to a guide, lower case without accents (English and Vietnamese). A typed
 * question that clearly matches one guide is answered with it, without the AI.
 */
const KEYWORDS: Record<string, string[]> = {
  "vehicle:block": ["no vehicle", "pick the vehicle", "chua chon phuong tien", "chon xe"],
  "missing:plate": ["plate", "bien so"],
  "missing:vehicle_owner": ["vehicle owner", "chu xe"],
  "missing:owner_email": ["owner email", "owner's email", "email chu xe"],
  "missing:notice_number": ["notice number", "so thong bao"],
  "missing:vehicle_model": ["brand", "model", "hang xe", "dong xe"],
  "missing:start_date": ["no date", "date missing", "thieu ngay"],
  "details:note": ["details missing", "still needed", "thieu thong tin"],
  "start_date:confirm": ["too soon", "qua gan", "register the card"],
  "space:block": ["no free space", "no space", "space taken", "waitlist", "het cho", "khong con cho", "danh sach cho"],
  "zone_full:block": ["zone full", "zone is full", "another zone", "khu het cho", "khu khac"],
  "space_limit:block": ["lease", "limit", "han muc", "hop dong"],
  "card:block": ["card", "the xe", "ma the"],
  "sender:block": ["sender", "not a member", "nguoi gui", "quyen"],
  "warn:no_vehicle": ["does not say which", "vehicle to replace", "xe can thay", "khong noi ro"],
  "warn:duplicate_plates": ["same plate", "duplicate", "trung bien", "hai xe cung"],
  "warn:no_space_held": ["holds no space", "no allocation", "khong co cho do"],
  "adjust:no_date": ["effective date", "ngay hieu luc"],
  "adjust:no_free_space": ["join the queue", "new type", "cho trong loai moi"],
  "adjust:new_vehicle": ["new vehicle", "no car", "no scooter", "xe loai moi"],
  "cancel:no_end_date": ["last day", "ngay cuoi", "ngay su dung cuoi"],
  "cancel:past_end": ["has passed", "past day", "da qua"],
};

function plain(text: string): string {
  return text
    .replace(/đ/g, "d")
    .replace(/Đ/g, "D")
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase();
}

/** The one guide a question clearly points to, or null (no match, or a tie: ask the AI). */
export function matchGuide(question: string): Guide | null {
  const q = plain(question);
  const scores = Object.entries(KEYWORDS)
    .map(([id, words]) => [id, words.filter((w) => q.includes(w)).length] as const)
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1]);
  if (scores.length === 0 || (scores.length > 1 && scores[0][1] === scores[1][1])) return null;
  return GUIDES[scores[0][0]] ?? null;
}

/** Common questions: a button shows the guide at once, with no AI call. */
export type Faq = { q: Text; guide: string; on?: string[] };

export const FAQ: Faq[] = [
  { q: t("Where do I add parking cards?", "Thêm thẻ xe ở đâu?"), guide: "card:block" },
  { q: t("What if there is no free space?", "Nếu hết chỗ thì sao?"), guide: "space:block" },
  { q: t("The plate is missing. What now?", "Thiếu biển số thì làm gì?"), guide: "missing:plate" },
  { q: t("The start date is too soon", "Ngày bắt đầu quá gần"), guide: "start_date:confirm" },
  { q: t("Who may request a space?", "Ai được xin chỗ đỗ xe?"), guide: "sender:block" },
  { q: t("The lease limit is reached", "Đã hết hạn mức thuê"), guide: "space_limit:block" },
];

/** The common questions for a guide: its own related ones, other guides' first. */
export function faqFor(guideId: string): Faq[] {
  return FAQ.filter((f) => f.guide !== guideId).slice(0, 3);
}

/** The guide for a backend check, or null when none is written yet. */
export function guideForCheck(key: string, level: string): Guide | null {
  return GUIDES[`${key}:${level}`] ?? null;
}

export function guideForMissing(field: string): Guide | null {
  return GUIDES[`missing:${field}`] ?? null;
}

/** Task flows for the Help page: a row of screens, each a labelled step. */
export type Flow = { id: string; title: Text; steps: { label: Text; where: Where }[] };

export const FLOWS: Flow[] = [
  {
    id: "new-space",
    title: t("Approve a new space", "Duyệt chỗ đỗ xe mới"),
    steps: [
      { where: "email", label: t("Open the request", "Mở yêu cầu") },
      { where: "dropdown", label: t("Pick vehicle and zone", "Chọn xe và khu") },
      { where: "input", label: t("Check the card", "Kiểm tra thẻ") },
      { where: "checkbox", label: t("Read the checks", "Xem các mục kiểm tra") },
      { where: "button", label: t("Approve", "Duyệt") },
    ],
  },
  {
    id: "change-vehicle",
    title: t("Change the vehicle on a space", "Đổi xe trên chỗ đỗ"),
    steps: [
      { where: "email", label: t("Open the request", "Mở yêu cầu") },
      { where: "dropdown", label: t("Vehicle to replace", "Chọn xe cần thay") },
      { where: "input", label: t("New plate", "Biển số mới") },
      { where: "button", label: t("Approve vehicle change", "Duyệt đổi xe") },
    ],
  },
  {
    id: "missing-details",
    title: t("A detail is missing", "Thiếu thông tin"),
    steps: [
      { where: "checkbox", label: t("Find the red chip", "Tìm thẻ đỏ") },
      { where: "button", label: t("How to fix", "Cách xử lý") },
      { where: "email", label: t("Reply or fill in", "Trả lời hoặc điền") },
    ],
  },
];
