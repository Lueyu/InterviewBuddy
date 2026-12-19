import { useNavigate } from 'react-router-dom';
import { useLocale } from '../../i18n';
import { humanizeInternalEnum } from '../kit/EditorialProvenance';
import { Icon } from '../kit/Icon';
import { CONSULTING_PACK_ID } from '../packCapabilities';
import { useOnboarding } from './OnboardingContext';

export default function GettingStartedChecklist() {
  const english = useLocale() === 'en';
  const text = (zh: string, en: string) => (english ? en : zh);
  const navigate = useNavigate();
  const { state, dismissChecklist, replayWizard } = useOnboarding();

  if (!state || !state.onboarding.show_checklist) return null;

  const { checklist, workspace } = state;
  const isConsulting = workspace.pack_id === CONSULTING_PACK_ID;
  const pct = checklist.total_count > 0
    ? Math.round((checklist.completed_count / checklist.total_count) * 100)
    : 0;

  const level = humanizeInternalEnum(workspace.target_level, english);
  const items = [
    {
      id: 'role',
      done: checklist.role_configured,
      label: text('设定目标岗位', 'Target role') + (level ? ` · ${level}` : ''),
      onClick: () => void replayWizard(),
    },
    {
      id: 'model',
      done: checklist.model_ready,
      label: checklist.model_ready
        ? text('AI 模型已就绪', 'AI model ready')
        : text('配置 AI 模型', 'Set up an AI model'),
      onClick: () => navigate('/settings'),
    },
    {
      id: 'practice',
      done: checklist.first_practice_done,
      label: text('完成首题或首场模考', 'First drill or mock exam'),
      onClick: () => navigate('/chat'),
    },
    {
      id: 'material',
      done: checklist.material_or_competency_checked,
      label: isConsulting
        ? text('导入材料或查看备战档案', 'Import material or view Prep Profile')
        : text('导入材料或查看数字分身', 'Import material or view Digital Twin'),
      onClick: () => navigate('/twin'),
    },
  ];

  return (
    <section
      className="cp-checklist-card"
      aria-label={text('上手清单', 'Getting started checklist')}
      data-testid="cp-getting-started-checklist"
    >
      <div className="cp-checklist-head">
        <span className="cp-tabular">
          {text(
            `上手清单 · ${checklist.completed_count} / ${checklist.total_count}`,
            `Checklist · ${checklist.completed_count} / ${checklist.total_count}`,
          )}
        </span>
        <button
          type="button"
          className="cp-checklist-dismiss"
          onClick={() => void dismissChecklist()}
          aria-label={text('收起上手清单', 'Dismiss checklist')}
        >
          {text('收起 ×', 'Hide ×')}
        </button>
      </div>

      <div className="cp-checklist-bar" aria-hidden="true">
        <div className="cp-checklist-bar-fill" style={{ width: `${pct}%` }} />
      </div>

      <ul className="cp-checklist-items">
        {items.map((item) => (
          <li key={item.id}>
            <button
              type="button"
              className={`cp-checklist-item-btn${item.done ? ' is-done' : ''}`}
              onClick={item.onClick}
            >
              <span className="cp-checklist-circle" aria-hidden="true">
                {item.done ? <Icon name="check" size={10} /> : null}
              </span>
              <span>{item.label}</span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
