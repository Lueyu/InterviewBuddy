import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { api, getWorkspace, selectWorkspace, switchWorkspace } from '../api/client';
import { useAppState } from '../components/AppState';
import { useLocale, useT } from '../i18n';
import { useWorkspaceSession } from './auth/AuthGate';
import { Icon } from './kit/Icon';
import './workspaceSwitcher.css';

type WorkspaceItem = {
  id: number;
  slug: string;
  name: string;
  is_demo: boolean;
  target_role?: string | null;
  target_level?: string | null;
};

type WorkspaceQuota = {
  max_workspaces: number | null;
  used_workspaces: number;
  shared_llm?: {
    enabled: boolean;
    daily_limit_cny: string;
    used_today_cny: string;
  };
};

type WorkspacesResponse = {
  workspaces: WorkspaceItem[];
  default_slug?: string;
  quota?: WorkspaceQuota;
};

export function WorkspaceSwitcher() {
  const t = useT();
  const english = useLocale() === 'en';
  const label = (zh: string, en: string) => (english ? en : zh);
  const location = useLocation();
  const navigate = useNavigate();
  const { wsOpen, setWsOpen } = useAppState();
  const { isOwner, activeWorkspace, switchWorkspace: switchSessionWorkspace } = useWorkspaceSession();
  const dialogRef = useRef<HTMLDivElement>(null);

  const [workspaces, setWorkspaces] = useState<WorkspaceItem[]>([]);
  const [quota, setQuota] = useState<WorkspaceQuota | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState('');
  const [newRole, setNewRole] = useState('');
  const [newLevel, setNewLevel] = useState('');
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editName, setEditName] = useState('');
  const [editRole, setEditRole] = useState('');
  const [editLevel, setEditLevel] = useState('');
  const [savingEdit, setSavingEdit] = useState(false);
  const [deletingBusyId, setDeletingBusyId] = useState<number | null>(null);
  const [personalBusy, setPersonalBusy] = useState(false);

  const currentSlug = activeWorkspace || getWorkspace();
  const ownedWorkspaces = useMemo(() => workspaces.filter((w) => !w.is_demo), [workspaces]);
  const demoWorkspaces = useMemo(() => workspaces.filter((w) => w.is_demo), [workspaces]);
  const usedCount = quota?.used_workspaces ?? ownedWorkspaces.length;
  const maxCount = quota?.max_workspaces ?? null;
  const limitReached = maxCount !== null && usedCount >= maxCount;

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await api.get<WorkspacesResponse>('/settings/workspaces');
      setWorkspaces(result.workspaces ?? []);
      setQuota(result.quota ?? null);
    } catch (e: unknown) {
      setError(String(e instanceof Error ? e.message : e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (wsOpen) void load();
  }, [wsOpen, load]);

  useEffect(() => {
    if (!wsOpen || typeof window === 'undefined') return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        setWsOpen(false);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [wsOpen, setWsOpen]);

  const select = (workspace: WorkspaceItem) => {
    if (!workspace.is_demo && workspace.slug !== 'demo') {
      const params = new URLSearchParams(location.search);
      if (params.has('demo')) {
        params.delete('demo');
        const qs = params.toString();
        navigate(`${location.pathname}${qs ? `?${qs}` : ''}`, { replace: true });
      }
    }
    selectWorkspace(workspace.slug);
    switchWorkspace(workspace.slug);
    switchSessionWorkspace(workspace.slug);
    setWsOpen(false);
  };

  const create = async (e?: React.FormEvent | React.MouseEvent) => {
    e?.preventDefault?.();
    if (limitReached) return;
    const name = newName.trim();
    if (!name) {
      setError(t('shell.workspaceNameRequired'));
      return;
    }
    setCreating(true);
    setError(null);
    try {
      const result = await api.post<{ workspace: WorkspaceItem }>('/settings/workspaces', {
        name,
        ...(newRole.trim() ? { target_role: newRole.trim() } : {}),
        ...(newLevel.trim() ? { target_level: newLevel.trim() } : {}),
      });
      setNewName('');
      setNewRole('');
      setNewLevel('');
      select(result.workspace);
    } catch (err: unknown) {
      setError(t('shell.workspaceCreateFailed', { error: String(err instanceof Error ? err.message : err) }));
    } finally {
      setCreating(false);
    }
  };

  const startEdit = (workspace: WorkspaceItem) => {
    setEditingId(workspace.id);
    setEditName(workspace.name);
    setEditRole(workspace.target_role ?? '');
    setEditLevel(workspace.target_level ?? '');
  };

  const saveEdit = async (workspace: WorkspaceItem) => {
    const name = editName.trim();
    if (!name) {
      setError(t('shell.workspaceNameRequired'));
      return;
    }
    setSavingEdit(true);
    setError(null);
    try {
      await api.patch(`/settings/workspaces/${workspace.id}`, {
        name,
        ...(editRole.trim() ? { target_role: editRole.trim() } : {}),
        ...(editLevel.trim() ? { target_level: editLevel.trim() } : {}),
      });
      setEditingId(null);
      await load();
    } catch (e: unknown) {
      setError(t('shell.saveFailed', { error: String(e instanceof Error ? e.message : e) }));
    } finally {
      setSavingEdit(false);
    }
  };

  const removeWorkspace = async (workspace: WorkspaceItem) => {
    if (deletingBusyId !== null) return;
    setDeletingBusyId(workspace.id);
    setError(null);
    try {
      const remainingOwned = ownedWorkspaces.filter((w) => w.id !== workspace.id);
      const wasCurrent = workspace.slug === currentSlug;
      await api.del(`/settings/workspaces/${workspace.id}`, { confirm_slug: workspace.slug });
      await load();
      if (wasCurrent && remainingOwned.length > 0) {
        select(remainingOwned[0]);
      }
    } catch (e: unknown) {
      setError(t('shell.deleteFailed', { error: String(e instanceof Error ? e.message : e) }));
    } finally {
      setDeletingBusyId(null);
    }
  };

  const personal = async () => {
    setPersonalBusy(true);
    setError(null);
    try {
      const result = await api.post<{ workspace: WorkspaceItem }>('/settings/workspaces/personal');
      select(result.workspace);
    } catch (e: unknown) {
      setError(String(e instanceof Error ? e.message : e));
      setPersonalBusy(false);
    }
  };

  if (!wsOpen) return null;

  const sharedLlm = quota?.shared_llm;
  const poolLimitNum = sharedLlm ? Math.max(0.01, Number.parseFloat(sharedLlm.daily_limit_cny) || 1) : 1;
  const poolUsedNum = sharedLlm ? Math.max(0, Number.parseFloat(sharedLlm.used_today_cny) || 0) : 0;
  const poolPct = Math.min(100, Math.round((poolUsedNum / poolLimitNum) * 100));

  return (
    <div
      className="ib-ws-mask"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) setWsOpen(false);
      }}
    >
      <div
        ref={dialogRef}
        className="ib-ws-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('shell.switchWorkspace')}
      >
        <header className="ib-ws-head">
          <div>
            <h2>{t('shell.switchWorkspace')}</h2>
            <p>
              {label(
                '按目标公司/岗位隔离面试档案与能力评估',
                'Isolate interview dossiers & competency evidence per role',
              )}
            </p>
          </div>
          <div className="ib-ws-head-right">
            {maxCount !== null && (
              <span className="ib-ws-pill is-accent" data-testid="cp-workspace-quota-badge">
                {label(`已创建 ${usedCount} / ${maxCount} 个空间`, `${usedCount} / ${maxCount} workspaces`)}
              </span>
            )}
            <button
              type="button"
              className="ib-ws-close"
              aria-label={label('关闭', 'Close')}
              onClick={() => setWsOpen(false)}
            >
              <Icon name="close" size={16} />
            </button>
          </div>
        </header>

        <div className="ib-ws-body">
          {sharedLlm?.enabled && (
            <div className="ib-ws-card" data-testid="cp-shared-llm-pool">
              <div className="ib-ws-row-between">
                <strong>{label('账号级共享模型日预算池', 'Account Shared LLM Daily Pool')}</strong>
                <span className="cp-tabular ib-ws-pool-num">
                  {`¥${sharedLlm.used_today_cny} / ¥${sharedLlm.daily_limit_cny}`}
                </span>
              </div>
              <div
                className="ib-ws-progress"
                role="progressbar"
                aria-valuenow={poolPct}
                aria-valuemin={0}
                aria-valuemax={100}
              >
                <div
                  className={`ib-ws-progress-fill${poolPct >= 90 ? ' is-warn' : ''}`}
                  style={{ width: `${poolPct}%` }}
                />
              </div>
              <p className="ib-ws-sub">
                {label(
                  '跨子空间汇总计算，绑定私有 BYOK 不占共享池',
                  'Aggregated across all owned workspaces; private BYOK keys bypass shared pool',
                )}
              </p>
            </div>
          )}

          {loading && <p className="ib-ws-sub">{t('shell.loadingWorkspaces')}</p>}
          {error && (
            <p className="ib-ws-error" role="alert">
              {error}
            </p>
          )}

          {ownedWorkspaces.map((w) => {
            const isEditing = editingId === w.id;
            const active = w.slug === currentSlug;
            const canDelete = ownedWorkspaces.length > 1 && !w.is_demo && w.slug !== 'personal';
            return (
              <div key={w.id} className={`ib-ws-card${active ? ' is-active' : ''}`}>
                {!isEditing ? (
                  <>
                    <div className="ib-ws-item-row">
                      <span className="ib-ws-icon" aria-hidden="true">
                        <Icon name="layers" size={16} />
                      </span>
                      <div className="ib-ws-item-main">
                        <div className="ib-ws-item-title">{w.name}</div>
                        <div className="ib-ws-sub">
                          {t('shell.workspaceWithSlug', {
                            label: t('shell.personalSpace'),
                            slug: w.slug,
                          })}
                        </div>
                      </div>
                      <div className="ib-ws-item-actions">
                        {active ? (
                          <span className="ib-ws-pill is-accent">{t('shell.activeWorkspace')}</span>
                        ) : (
                          <button type="button" className="ib-ws-btn" onClick={() => select(w)}>
                            {t('shell.enterWorkspace')}
                          </button>
                        )}
                        <button type="button" className="ib-ws-btn" onClick={() => startEdit(w)}>
                          {t('shell.edit')}
                        </button>
                        {canDelete && (
                          <button
                            type="button"
                            className="ib-ws-btn is-danger"
                            data-testid={`cp-delete-workspace-${w.slug}`}
                            aria-label={label(`删除 ${w.name}`, `Delete ${w.name}`)}
                            disabled={deletingBusyId === w.id}
                            onClick={() => void removeWorkspace(w)}
                          >
                            {deletingBusyId === w.id ? t('shell.deleting') : label('删除', 'Delete')}
                          </button>
                        )}
                      </div>
                    </div>
                    {(w.target_role || w.target_level) && (
                      <div className="ib-ws-sub ib-ws-meta">
                        {t('shell.roleAndLevel', {
                          role: w.target_role ?? '—',
                          level: w.target_level ?? '—',
                        })}
                      </div>
                    )}
                  </>
                ) : (
                  <div className="ib-ws-form-grid">
                    <label className="ib-ws-field">
                      <span>{t('shell.workspaceName')}</span>
                      <input
                        value={editName}
                        onChange={(e) => setEditName(e.target.value)}
                        maxLength={120}
                      />
                    </label>
                    <div className="ib-ws-form-pair">
                      <label className="ib-ws-field">
                        <span>{t('shell.targetRole')}</span>
                        <input
                          value={editRole}
                          onChange={(e) => setEditRole(e.target.value)}
                          maxLength={160}
                        />
                      </label>
                      <label className="ib-ws-field">
                        <span>{t('shell.targetLevel')}</span>
                        <input
                          value={editLevel}
                          onChange={(e) => setEditLevel(e.target.value)}
                          maxLength={16}
                          placeholder={t('shell.levelExample')}
                        />
                      </label>
                    </div>
                    <div className="ib-ws-item-actions">
                      <button
                        type="button"
                        className="ib-ws-btn is-primary"
                        disabled={savingEdit || !editName.trim()}
                        onClick={() => void saveEdit(w)}
                      >
                        {savingEdit ? t('shell.creating') : t('shell.save')}
                      </button>
                      <button type="button" className="ib-ws-btn" onClick={() => setEditingId(null)}>
                        {t('shell.cancel')}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}

          <form
            className="ib-ws-card ib-ws-form-grid"
            data-testid="cp-create-workspace-form"
            onSubmit={(e) => void create(e)}
          >
            <p className="ib-ws-form-title">
              {label('+ 新建求职工作区', '+ Create Job-Search Workspace')}
            </p>
            {limitReached && (
              <p className="ib-ws-sub" role="status">
                {label(
                  `已达单账号最多 ${maxCount} 个求职工作区上限，删除闲置空间后可继续新建。`,
                  `Workspace limit (${maxCount}) reached. Delete an unused workspace to create another.`,
                )}
              </p>
            )}
            <label className="ib-ws-field">
              <span>{t('shell.workspaceName')}</span>
              <input
                data-testid="cp-new-ws-name"
                disabled={limitReached || creating}
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                maxLength={120}
                placeholder={label('例如：字节跳动 · 商业化产品经理', 'e.g. ByteDance · Product Manager')}
              />
            </label>
            <div className="ib-ws-form-pair">
              <label className="ib-ws-field">
                <span>{t('shell.targetRole')}</span>
                <input
                  data-testid="cp-new-ws-role"
                  disabled={limitReached || creating}
                  value={newRole}
                  onChange={(e) => setNewRole(e.target.value)}
                  maxLength={160}
                  placeholder={label('例如：商业化产品经理', 'e.g. Growth PM')}
                />
              </label>
              <label className="ib-ws-field">
                <span>{t('shell.targetLevel')}</span>
                <input
                  disabled={limitReached || creating}
                  value={newLevel}
                  onChange={(e) => setNewLevel(e.target.value)}
                  maxLength={16}
                  placeholder={t('shell.levelExample')}
                />
              </label>
            </div>
            <div>
              <button
                type="button"
                className="ib-ws-btn is-primary"
                data-testid="cp-create-workspace-submit"
                disabled={creating || limitReached || !newName.trim()}
                onClick={(e) => void create(e)}
              >
                {creating ? t('shell.creating') : t('shell.create')}
              </button>
            </div>
          </form>

          {demoWorkspaces.map((w) => {
            const active = w.slug === currentSlug;
            return (
              <div key={w.id} className={`ib-ws-card${active ? ' is-active' : ''}`}>
                <div className="ib-ws-item-row">
                  <span className="ib-ws-icon" aria-hidden="true">
                    <Icon name="sparkles" size={16} />
                  </span>
                  <div className="ib-ws-item-main">
                    <div className="ib-ws-title-row">
                      <span className="ib-ws-item-title">{w.name}</span>
                      <span className="ib-ws-pill" data-testid="cp-demo-readonly-pill">
                        {label('只读演示', 'READ-ONLY')}
                      </span>
                    </div>
                    <div className="ib-ws-sub">
                      {t('shell.workspaceWithSlug', {
                        label: t('shell.demoSpace'),
                        slug: w.slug,
                      })}
                    </div>
                  </div>
                  <div className="ib-ws-item-actions">
                    {active ? (
                      <span className="ib-ws-pill is-accent">{t('shell.activeWorkspace')}</span>
                    ) : (
                      <button type="button" className="ib-ws-btn" onClick={() => select(w)}>
                        {t('shell.enterWorkspace')}
                      </button>
                    )}
                  </div>
                </div>
                {(w.target_role || w.target_level) && (
                  <div className="ib-ws-sub ib-ws-meta">
                    {t('shell.roleAndLevel', {
                      role: w.target_role ?? '—',
                      level: w.target_level ?? '—',
                    })}
                  </div>
                )}
              </div>
            );
          })}

          {isOwner && !workspaces.some((w) => w.slug === 'personal') && (
            <button
              type="button"
              className="ib-ws-btn"
              disabled={personalBusy}
              onClick={() => void personal()}
            >
              {personalBusy ? t('shell.openingPersonalWorkspace') : t('shell.enterPersonalWorkspace')}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export default WorkspaceSwitcher;
