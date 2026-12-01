import { Panel, SectionHeader } from "@/components/ops";

/**
 * Ops Hub > Staff allowed list (UI/UX template). The allowed list itself comes with staff
 * sign-in (#19 task 5, `staff_users`); until it has an API, this page says so.
 */
export function StaffListPage() {
  return (
    <>
      <SectionHeader
        title="Staff allowed list"
        lead="Only people on this list can sign in. Each person has one role."
      />
      <Panel title="Coming soon">
        <p className="ops-note" style={{ margin: 0 }}>
          This page arrives with staff sign-in. Until then, the BeBee administrator adds and removes
          staff on the allowed list directly on the server.
        </p>
      </Panel>
    </>
  );
}
