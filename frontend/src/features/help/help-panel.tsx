"use client";

import { Button, Drawer, Input, Segmented, Spin } from "antd";
import { createContext, type ReactNode, useCallback, useContext, useState } from "react";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { faqFor, GUIDES, type Guide, type Lang, matchGuide, type Where } from "./guides";

/**
 * The "How to fix" side panel (DC-85). Any warning or failed check calls `open(guide)`;
 * the panel slides in beside the request, so the staff member never leaves the page.
 */

type HelpContext = { open: (guide: Guide) => void; lang: Lang; setLang: (l: Lang) => void };

const Ctx = createContext<HelpContext | null>(null);

const LANG_KEY = "deeco.help.lang";

function initialLang(): Lang {
  if (typeof window === "undefined") return "en";
  const saved = window.localStorage.getItem(LANG_KEY);
  return saved === "vi" ? "vi" : "en";
}

export function HelpProvider({ children }: { children: ReactNode }) {
  const [guide, setGuide] = useState<Guide | null>(null);
  const [lang, setLangState] = useState<Lang>(initialLang);

  const setLang = useCallback((l: Lang) => {
    setLangState(l);
    window.localStorage.setItem(LANG_KEY, l);
  }, []);

  const open = useCallback((g: Guide) => {
    setGuide(g);
    // Flash the part of the page the guide is about, so the eye lands there.
    if (g.target) {
      const el = document.querySelector<HTMLElement>(`[aria-label="${g.target}"]`);
      el?.scrollIntoView({ behavior: "smooth", block: "center" });
      el?.classList.add("hp-flash");
      window.setTimeout(() => el?.classList.remove("hp-flash"), 2400);
    }
  }, []);

  return (
    <Ctx.Provider value={{ open, lang, setLang }}>
      {children}
      <Drawer
        open={guide !== null}
        onClose={() => setGuide(null)}
        size={420}
        mask={false}
        title={guide ? guide.title[lang] : ""}
        extra={
          <Segmented<Lang>
            size="small"
            value={lang}
            onChange={setLang}
            options={[
              { label: "EN", value: "en" },
              { label: "VI", value: "vi" },
            ]}
          />
        }
      >
        {guide && <GuideBody key={guide.id} guide={guide} lang={lang} />}
      </Drawer>
    </Ctx.Provider>
  );
}

export function useHelp(): HelpContext {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useHelp needs HelpProvider");
  return ctx;
}

type HelpAnswer = { guide_id: string | null; ai_available: boolean; limited?: boolean };

const ASK_TEXT = {
  en: {
    heading: "Still stuck? Ask",
    placeholder: "Type your question",
    send: "Ask",
    note: "Do not type customer names or phone numbers. The assistant only explains; it changes nothing.",
    failed: "Could not ask just now. Follow the steps above.",
    none: "No guide for this yet. Ask a colleague.",
    limited: "You have used today's questions. Use the guides, or ask a colleague.",
    common: "Common questions",
    open: "Open guide",
  },
  vi: {
    heading: "Vẫn chưa rõ? Hỏi thêm",
    placeholder: "Nhập câu hỏi",
    send: "Hỏi",
    note: "Không nhập tên hay số điện thoại khách. Trợ lý chỉ giải thích, không thay đổi dữ liệu.",
    failed: "Chưa hỏi được lúc này. Hãy làm theo các bước ở trên.",
    none: "Chưa có hướng dẫn cho việc này. Hãy hỏi đồng nghiệp.",
    limited: "Bạn đã dùng hết số câu hỏi hôm nay. Hãy xem hướng dẫn hoặc hỏi đồng nghiệp.",
    common: "Câu hỏi thường gặp",
    open: "Mở hướng dẫn",
  },
} as const;

/** A follow-up question, answered by the help assistant from the manual. Text only. */
function AskBox({ guide, lang }: { guide: Guide; lang: Lang }) {
  const [tenantId] = useDevTenant();
  const { open } = useHelp();
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState<HelpAnswer | null>(null);
  const [failed, setFailed] = useState(false);
  // A guide shown without the AI: a common question, or a clear keyword match.
  const [shown, setShown] = useState<Guide | null>(null);
  const text = ASK_TEXT[lang];

  async function send() {
    const q = question.trim();
    if (!q || busy) return;
    setFailed(false);
    const direct = matchGuide(q);
    if (direct) {
      setAnswer(null);
      setShown(direct);
      return;
    }
    setShown(null);
    setBusy(true);
    try {
      setAnswer(
        await tenantRequest<HelpAnswer>(tenantId, "/requests/help-question", "POST", {
          question: q,
          guide_id: guide.id,
          // The manual lives only here; the backend picks one of these ids.
          guides: Object.values(GUIDES).map((g) => ({ id: g.id, title: g.title.en, why: g.why.en })),
        }),
      );
    } catch {
      setAnswer(null);
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  const picked = shown ?? (answer?.guide_id ? (GUIDES[answer.guide_id] ?? null) : null);

  return (
    <section className="hp-ask" aria-label={text.heading}>
      <h3>{text.common}</h3>
      <div className="hp-faq">
        {faqFor(guide.id).map((f) => (
          <Button
            key={f.q.en}
            size="small"
            onClick={() => {
              setAnswer(null);
              setFailed(false);
              setShown(GUIDES[f.guide] ?? null);
            }}
          >
            {f.q[lang]}
          </Button>
        ))}
      </div>
      <h3>{text.heading}</h3>
      <Input.TextArea
        value={question}
        onChange={(e) => setQuestion(e.target.value)}
        placeholder={text.placeholder}
        maxLength={500}
        autoSize={{ minRows: 2, maxRows: 4 }}
        aria-label={text.placeholder}
        onPressEnter={(e) => {
          if (!e.shiftKey) {
            e.preventDefault();
            void send();
          }
        }}
      />
      <p className="hp-note">{text.note}</p>
      <Button type="primary" onClick={() => void send()} disabled={!question.trim() || busy}>
        {text.send}
      </Button>
      <div aria-live="polite">
        {busy && <Spin size="small" />}
        {failed && <p className="hp-answer">{text.failed}</p>}
        {answer && !answer.ai_available && !busy && <p className="hp-answer">{text.failed}</p>}
        {answer?.limited && !busy && <p className="hp-answer">{text.limited}</p>}
        {answer?.ai_available && !answer.limited && !picked && !busy && (
          <p className="hp-answer">{text.none}</p>
        )}
        {picked && !busy && (
          <div className="hp-picked">
            <h4>{picked.title[lang]}</h4>
            <GuideSteps guide={picked} lang={lang} />
            {picked.id !== guide.id && (
              <Button size="small" onClick={() => open(picked)}>
                {text.open}
              </Button>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function GuideSteps({ guide, lang }: { guide: Guide; lang: Lang }) {
  return (
    <ol className="hp-steps">
      {guide.steps.map((s, i) => (
        <li key={i} className="hp-step">
          <span className="hp-num" aria-hidden>
            {i + 1}
          </span>
          <div>
            <Mock where={s.where} label={s.label[lang]} />
            <p>{s.text[lang]}</p>
          </div>
        </li>
      ))}
    </ol>
  );
}

function GuideBody({ guide, lang }: { guide: Guide; lang: Lang }) {
  return (
    <div className="hp-body">
      <p className="hp-why">{guide.why[lang]}</p>
      <GuideSteps guide={guide} lang={lang} />
      <AskBox guide={guide} lang={lang} />
    </div>
  );
}

/** A small drawing of the control a step points at, so staff recognise it on screen. */
export function Mock({ where, label }: { where: Where; label: string }) {
  switch (where) {
    case "dropdown":
      return (
        <div className="hp-mock hp-mock-input">
          <span>{label}</span>
          <span aria-hidden>⌄</span>
        </div>
      );
    case "input":
      return (
        <div className="hp-mock hp-mock-input">
          <span>{label}</span>
        </div>
      );
    case "date":
      return (
        <div className="hp-mock hp-mock-input">
          <span>{label}</span>
          <span aria-hidden>▦</span>
        </div>
      );
    case "checkbox":
      return (
        <div className="hp-mock hp-mock-check">
          <span className="hp-box" aria-hidden />
          <span>{label}</span>
        </div>
      );
    case "email":
      return (
        <div className="hp-mock hp-mock-email">
          <span aria-hidden>✉</span>
          <span>{label}</span>
        </div>
      );
    case "button":
      return (
        <div className="hp-mock hp-mock-button">
          <span>{label}</span>
        </div>
      );
    default:
      return <div className="hp-mock">{label}</div>;
  }
}

/** The "How to fix" link next to a warning or a failed check. */
export function HowToFix({ guideId, guide }: { guideId?: string; guide?: Guide | null }) {
  const { open, lang } = useHelp();
  const g = guide ?? (guideId ? GUIDES[guideId] : null);
  if (!g) return null;
  return (
    <Button
      type="link"
      size="small"
      className="hp-fix"
      onClick={() => open(g)}
      aria-label={`${lang === "vi" ? "Cách xử lý" : "How to fix"}: ${g.title[lang]}`}
    >
      {lang === "vi" ? "Cách xử lý" : "How to fix"}
    </Button>
  );
}
