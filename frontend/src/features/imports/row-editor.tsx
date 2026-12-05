"use client";

import { AutoComplete, Button, Form, Input, Modal, Select } from "antd";
import { useState } from "react";

/**
 * Correct one row of an uploaded file on the check screen (#79). The page turns the changed
 * values into cell corrections, which the server writes into the file before checking it
 * again, so a corrected value goes through the same checks as the rest of the file. The
 * staff member's own Excel file is not changed.
 */

/** A row's Edit button on the check screen: any row can be edited, not only one with a problem. */
export function EditButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button size="small" className="import-edit" aria-label={label} onClick={onClick}>
      <span aria-hidden="true">✎</span> Edit
    </Button>
  );
}

/** A cell staff corrected: sent with the file on every check, load and download. */
export type CellEdit = {
  sheet: string;
  row: number;
  column: number;
  value: string | null;
};

export const editKey = (edit: { sheet: string; row: number; column?: number }) =>
  edit.column === undefined ? `${edit.sheet}|${edit.row}` : `${edit.sheet}|${edit.row}|${edit.column}`;

export type EditField = {
  key: string;
  label: string;
  value: string | null;
  /** Suggested values; other text may still be typed (the import reads aliases too). */
  choices?: string[];
  /** Only these values: a dropdown. */
  options?: { value: string; label: string }[];
  placeholder?: string;
};

export function RowEditor({
  title,
  problems,
  fields,
  onSave,
  onClose,
}: {
  title: string;
  problems: { errors: string[]; warnings: string[] };
  fields: EditField[];
  /** Only the values that changed; empty text is sent as null (clears the cell). */
  onSave: (changed: Record<string, string | null>) => Promise<void>;
  onClose: () => void;
}) {
  const [form] = Form.useForm<Record<string, string | undefined>>();
  const [saving, setSaving] = useState(false);
  const initial = Object.fromEntries(fields.map((f) => [f.key, f.value ?? undefined]));

  async function save() {
    const values = form.getFieldsValue();
    const changed: Record<string, string | null> = {};
    for (const field of fields) {
      const value = (values[field.key] ?? "").trim() || null;
      if (value !== (field.value ?? null)) changed[field.key] = value;
    }
    if (!Object.keys(changed).length) {
      onClose();
      return;
    }
    setSaving(true);
    try {
      await onSave(changed);
      onClose();
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      title={title}
      okText="Save and check again"
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={save}
      onCancel={onClose}
      width={fields.length > 4 ? 760 : 560}
      destroyOnHidden
    >
      {(problems.errors.length > 0 || problems.warnings.length > 0) && (
        <div className="import-editor-problems">
          {problems.errors.map((text) => (
            <div key={`e-${text}`} className="import-issue import-issue-error">
              <b>Error</b>
              <span>{text}</span>
            </div>
          ))}
          {problems.warnings.map((text) => (
            <div key={`w-${text}`} className="import-issue import-issue-warning">
              <b>Check</b>
              <span>{text}</span>
            </div>
          ))}
        </div>
      )}
      <Form
        form={form}
        layout="vertical"
        initialValues={initial}
        requiredMark={false}
        onFinish={save}
        className={fields.length > 4 ? "import-editor-form import-editor-two" : "import-editor-form"}
      >
        {fields.map((field) => (
          <Form.Item key={field.key} name={field.key} label={field.label}>
            {field.options ? (
              <Select allowClear options={field.options} placeholder={field.placeholder} />
            ) : field.choices?.length ? (
              <AutoComplete
                allowClear
                options={field.choices.map((value) => ({ value }))}
                placeholder={field.placeholder}
              />
            ) : (
              <Input allowClear placeholder={field.placeholder} />
            )}
          </Form.Item>
        ))}
      </Form>
      <p className="ops-note" style={{ margin: 0 }}>
        Your edit is used when you load and is in the checked file you download. Your own Excel file is not
        changed.
      </p>
    </Modal>
  );
}
