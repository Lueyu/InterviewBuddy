import { Icon } from "../kit/Icon";

interface MasteryAntiPeekVeilProps {
  currentRound: number;
  totalQuestions: number;
  scoreCap: number;
  busy?: boolean;
  english?: boolean;
  onReturnToSrs: () => void;
  onConfirmPeek: () => void;
}

export function MasteryAntiPeekVeil({
  currentRound,
  totalQuestions,
  scoreCap,
  busy = false,
  english = false,
  onReturnToSrs,
  onConfirmPeek,
}: MasteryAntiPeekVeilProps) {
  const copy = (zh: string, en: string) => (english ? en : zh);
  const clampedRound = Math.min(Math.max(1, currentRound), Math.max(1, totalQuestions));

  return (
    <div
      className="cp-study-antipeek-veil"
      data-testid="study-antipeek-veil"
      role="dialog"
      aria-modal="false"
      aria-label={copy("3 问通关正文防偷看遮罩", "Closed-book anti-peek lock")}
    >
      <div className="cp-study-antipeek-card">
        <span className="cp-study-antipeek-eyebrow">
          <Icon name="shield-check" size={13} />
          <span>
            {copy(
              `无情 3 问通关进行中 · 第 ${clampedRound}/${totalQuestions} 问`,
              `Mastery Gate Active · Round ${clampedRound}/${totalQuestions}`,
            )}
          </span>
        </span>
        <h3>{copy("精读正文与代码批注已防偷看遮罩", "Lesson Prose Masked During Closed-Book Gate")}</h3>
        <p>
          {copy(
            `为确保闭卷口述的真实度，通关期间自动隐藏本讲正文与源码解析。若现在解开偷看，系统将写入翻看记录并将本轮得分强制封顶 ${scoreCap} 分判重来。`,
            `Prose and code walkthroughs stay hidden during your closed-book gate. Peeking records an exposure event and caps this round at ${scoreCap} (Again).`,
          )}
        </p>
        <div className="cp-study-antipeek-actions">
          <button
            type="button"
            className="cp-study-antipeek-btn is-primary"
            data-testid="study-antipeek-return-btn"
            onClick={onReturnToSrs}
          >
            {copy("返回 SRS 抽查进度", "Back to SRS Gate")}
          </button>
          <button
            type="button"
            className="cp-study-antipeek-btn is-danger"
            data-testid="study-antipeek-confirm-btn"
            disabled={busy}
            onClick={onConfirmPeek}
          >
            {busy
              ? copy("记录中…", "Recording…")
              : copy(`确认偷看（本轮封顶 ${scoreCap} 分）`, `Peek Anyway (Cap ${scoreCap})`)}
          </button>
        </div>
      </div>
    </div>
  );
}
