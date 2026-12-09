"use client";

import { Segmented } from "antd";
import { FLOWS, GUIDES, type Lang } from "./guides";
import { HowToFix, Mock, useHelp } from "./help-panel";

/** The visual manual (DC-85): each task as a row of small screens, then every fix guide. */
export function HelpPage() {
  const { lang, setLang } = useHelp();
  return (
    <div className="hp-page">
      <div className="hp-head">
        <h1>{lang === "vi" ? "Hướng dẫn sử dụng" : "How to use the app"}</h1>
        <Segmented<Lang>
          value={lang}
          onChange={setLang}
          options={[
            { label: "English", value: "en" },
            { label: "Tiếng Việt", value: "vi" },
          ]}
        />
      </div>

      <section className="hp-flow" aria-label="On screen">
        <h2>{lang === "vi" ? "Trên màn hình" : "On the screen"}</h2>
        <div className="hp-shots">
          <figure>
            {/* eslint-disable-next-line @next/next/no-img-element -- static export: no image optimiser */}
            <img
              src="/help/checks-before-approving.png"
              alt={
                lang === "vi"
                  ? "Mục kiểm tra trước khi duyệt, có dấu ✗ và liên kết Cách xử lý"
                  : "Checks before approving, with a ✗ and a How to fix link"
              }
            />
            <figcaption>
              {lang === "vi"
                ? "Dấu ✗ nghĩa là chưa duyệt được. Bấm “Cách xử lý” bên cạnh."
                : "A ✗ means approval is blocked. Click “How to fix” beside it."}
            </figcaption>
          </figure>
          <figure>
            {/* eslint-disable-next-line @next/next/no-img-element -- static export: no image optimiser */}
            <img
              src="/help/fix-panel-open.png"
              alt={
                lang === "vi"
                  ? "Bảng Cách xử lý mở bên phải màn hình duyệt"
                  : "The How to fix panel open beside the approve screen"
              }
            />
            <figcaption>
              {lang === "vi"
                ? "Bảng mở ngay bên cạnh, không rời khỏi yêu cầu."
                : "The panel opens beside the request. You never leave the page."}
            </figcaption>
          </figure>
        </div>
      </section>

      {FLOWS.map((f) => (
        <section key={f.id} className="hp-flow" aria-label={f.title[lang]}>
          <h2>{f.title[lang]}</h2>
          <ol className="hp-flow-row">
            {f.steps.map((s, i) => (
              <li key={i}>
                <span className="hp-num" aria-hidden>
                  {i + 1}
                </span>
                <Mock where={s.where} label={s.label[lang]} />
              </li>
            ))}
          </ol>
        </section>
      ))}

      <section aria-label="Fix guides">
        <h2>{lang === "vi" ? "Khi có cảnh báo" : "When a warning shows"}</h2>
        <ul className="hp-guides">
          {Object.values(GUIDES).map((g) => (
            <li key={g.id}>
              <span>{g.title[lang]}</span>
              <HowToFix guide={g} />
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
