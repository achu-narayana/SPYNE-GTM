import { useEffect, useState } from "react";
import { useReveal, useScrollProgress } from "../hooks";
import "./decor.css";

/** A small folded paper plane that drifts and banks. Pure SVG and CSS. */
export function PaperPlane({ className = "" }: { className?: string }) {
  return (
    <svg className={`plane ${className}`} viewBox="0 0 120 80" aria-hidden>
      <defs>
        <linearGradient id="pp-a" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#9fbaf2" />
          <stop offset="1" stopColor="#3a6fd8" />
        </linearGradient>
        <linearGradient id="pp-b" x1="0" y1="1" x2="1" y2="0">
          <stop offset="0" stopColor="#5f8ce4" />
          <stop offset="1" stopColor="#cbd9f8" />
        </linearGradient>
      </defs>
      <path d="M4 44 L116 6 L52 54 Z" fill="url(#pp-a)" />
      <path d="M52 54 L116 6 L70 74 Z" fill="url(#pp-b)" />
      <path d="M52 54 L58 70 L70 74 Z" fill="#2c5bbd" opacity="0.8" />
    </svg>
  );
}

/** Blurred, layered glass bars like a stack of outgoing messages. */
export function GlassStack() {
  return (
    <div className="glass-stack" aria-hidden>
      {[0, 1, 2, 3, 4].map((i) => (
        <span key={i} className={`glass-bar b${i}`} />
      ))}
    </div>
  );
}

/** Headline with a cycling last word, like "worth sending / replying". */
export function CyclingWord({ words, interval = 2600 }: { words: string[]; interval?: number }) {
  const [index, setIndex] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setIndex((i) => (i + 1) % words.length), interval);
    return () => window.clearInterval(timer);
  }, [words.length, interval]);
  return (
    <span className="cycle" aria-live="polite">
      {words.map((word, i) => (
        <span key={word} className={i === index ? "on" : ""} aria-hidden={i !== index}>{word}</span>
      ))}
    </span>
  );
}

/** Paragraphs whose words darken as the reader scrolls past them. */
export function ScrollText({ paragraphs, highlight }: { paragraphs: string[]; highlight?: string }) {
  const { ref, progress } = useScrollProgress<HTMLDivElement>();
  const words = paragraphs.map((p) => p.split(" "));
  const total = words.reduce((n, w) => n + w.length, 0);
  let seen = 0;
  return (
    <div ref={ref} className="scroll-text">
      {words.map((paragraph, pi) => (
        <p key={pi} className="lead-text">
          {paragraph.map((word, wi) => {
            const lit = seen++ / total < progress * 1.15;
            return (
              <span key={wi} className={lit ? "lit" : ""}>{word} </span>
            );
          })}
          {pi === words.length - 1 && highlight ? (
            <span className={`hl ${progress > 0.85 ? "on" : ""}`}>{highlight}</span>
          ) : null}
        </p>
      ))}
    </div>
  );
}

export function Reveal({ children, className = "", delay = 0 }: { children: React.ReactNode; className?: string; delay?: number }) {
  const ref = useReveal<HTMLDivElement>();
  return (
    <div ref={ref} className={`reveal ${className}`} style={{ transitionDelay: `${delay}ms` }}>
      {children}
    </div>
  );
}

export function StatCard({ tone, tag, value, note, tilt = 0 }: { tone: "green" | "lavender" | "grey"; tag: string; value: string; note: string; tilt?: number }) {
  return (
    <div className={`stat-card ${tone}`} style={{ transform: `rotate(${tilt}deg)` }}>
      <span className="pill">{tag}</span>
      <div>
        <div className="stat-value">{value}</div>
        <div className="stat-note">{note}</div>
      </div>
    </div>
  );
}

export function initials(name: string) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]?.toUpperCase()).join("");
}
