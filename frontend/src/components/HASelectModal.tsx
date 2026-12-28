import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2, Save, Search, SlidersHorizontal, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../api/client';
import type { HASelectEntity, Printer, PrinterHASelect } from '../api/client';
import { Button } from './Button';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';

interface Props {
  select?: PrinterHASelect | null;
  printers: Printer[];
  onClose: () => void;
}

const MAX_PREVIEW_OPTIONS = 5;
const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function formatOptionsPreview(options: string[]): string {
  if (options.length === 0) return '';
  if (options.length <= MAX_PREVIEW_OPTIONS) return options.join(', ');
  return `${options.slice(0, MAX_PREVIEW_OPTIONS).join(', ')} (+${options.length - MAX_PREVIEW_OPTIONS})`;
}

export function HASelectModal({ select, printers, onClose }: Props) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const idPrefix = useId();
  const mountedRef = useRef(true);
  const dialogRef = useRef<HTMLDivElement>(null);
  const isEditing = !!select;
  const canSave = isEditing ? hasPermission('smart_plugs:update') : hasPermission('smart_plugs:create');
  const canDelete = hasPermission('smart_plugs:delete');

  const [printerId, setPrinterId] = useState<number | ''>(select?.printer_id ?? printers[0]?.id ?? '');
  const [entityId, setEntityId] = useState(select?.entity_id ?? '');
  const [name, setName] = useState(select?.name ?? '');
  const [showOnCard, setShowOnCard] = useState(select?.show_on_printer_card ?? true);
  const [showInCamera, setShowInCamera] = useState(select?.show_in_camera_view ?? false);
  const [search, setSearch] = useState('');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.focus();
    return () => {
      mountedRef.current = false;
      if (previousFocus?.isConnected) {
        previousFocus.focus();
      }
    };
  }, []);

  const { data: settings } = useQuery({
    queryKey: ['settings'],
    queryFn: api.getSettings,
  });
  const haConfigured = !!(settings?.ha_enabled && settings?.ha_url && settings?.ha_token);

  const { data: entities, isLoading: entitiesLoading, error: entitiesError } = useQuery({
    queryKey: ['bindableHASelectEntities'],
    queryFn: () => api.getBindableHASelectEntities(),
    enabled: haConfigured,
  });

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    const all = entities ?? [];
    if (!needle) return all;
    return all.filter(
      (e) =>
        e.entity_id.toLowerCase().includes(needle) ||
        e.friendly_name.toLowerCase().includes(needle) ||
        e.options.some((opt) => opt.toLowerCase().includes(needle))
    );
  }, [entities, search]);

  const pickEntity = (entity: HASelectEntity) => {
    setEntityId(entity.entity_id);
    if (!name.trim()) setName(entity.friendly_name.slice(0, 100));
  };

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['haSelects'] });
    queryClient.invalidateQueries({ queryKey: ['haSelectStates'] });
  };

  const saveMutation = useMutation({
    mutationFn: () => {
      const payload = {
        name: name.trim(),
        entity_id: entityId,
        show_on_printer_card: showOnCard,
        show_in_camera_view: showInCamera,
      };
      return isEditing
        ? api.updateHASelect(select.id, payload)
        : api.createHASelect({ ...payload, printer_id: Number(printerId) });
    },
    onSuccess: () => {
      invalidate();
      showToast(isEditing ? t('haSelects.toast.updated') : t('haSelects.toast.created'), 'success');
      if (mountedRef.current) onClose();
    },
    onError: (err: Error) => {
      if (mountedRef.current) setError(err.message);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: () => api.deleteHASelect(select!.id),
    onSuccess: () => {
      invalidate();
      showToast(t('haSelects.toast.deleted'), 'success');
      if (mountedRef.current) onClose();
    },
    onError: (err: Error) => {
      if (mountedRef.current) setError(err.message);
    },
  });

  const isPending = saveMutation.isPending || deleteMutation.isPending;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isPending) {
        onClose();
        return;
      }
      if (e.key !== 'Tab' || !dialogRef.current) return;
      const focusable = Array.from(dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
      if (focusable.length === 0) {
        e.preventDefault();
        dialogRef.current.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (!dialogRef.current.contains(active)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
      } else if (e.shiftKey && (active === first || active === dialogRef.current)) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && active === last) {
        e.preventDefault();
        first.focus();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isPending, onClose]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSave || isPending) return;
    setError(null);
    if (!entityId) return setError(t('haSelects.error.pickEntity'));
    if (!name.trim()) return setError(t('haSelects.error.nameRequired'));
    if (printerId === '') return setError(t('haSelects.error.printerRequired'));
    saveMutation.mutate();
  };

  return (
    <div
      className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4"
      onClick={isPending ? undefined : onClose}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={`${idPrefix}-title`}
        tabIndex={-1}
        className="bg-bambu-dark-secondary rounded-xl border border-bambu-dark-tertiary w-full max-w-lg max-h-[90vh] overflow-y-auto focus:outline-none"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-6 py-4 border-b border-bambu-dark-tertiary">
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-full bg-bambu-green/20 text-bambu-green">
              <SlidersHorizontal className="w-5 h-5" />
            </div>
            <h2 id={`${idPrefix}-title`} className="text-lg font-semibold text-white">
              {isEditing ? t('haSelects.editTitle') : t('haSelects.addTitle')}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isPending}
            aria-label={t('common.close')}
            className="text-bambu-gray hover:text-white transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          {error && (
            <div className="p-3 bg-red-100 dark:bg-red-500/20 border border-red-300 dark:border-red-500/50 rounded-lg text-sm text-red-700 dark:text-red-400">
              {error}
            </div>
          )}

          {!isEditing && (
            <div>
              <label htmlFor={`${idPrefix}-printer`} className="block text-sm text-bambu-gray mb-1">
                {t('haSelects.printer')}
              </label>
              <select
                id={`${idPrefix}-printer`}
                value={printerId}
                disabled={!canSave || isPending}
                onChange={(e) => setPrinterId(e.target.value === '' ? '' : Number(e.target.value))}
                className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {printers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
          )}

          {!haConfigured && (
            <div className="p-3 bg-yellow-100 dark:bg-yellow-500/20 border border-yellow-400 dark:border-yellow-500/50 rounded-lg text-sm text-yellow-700 dark:text-yellow-400">
              {t('smartPlugs.haNotConfigured')}{' '}
              <span className="font-medium">{t('smartPlugs.haSettingsPath')}</span>
            </div>
          )}

          <div>
            <label
              htmlFor={`${idPrefix}-entity-search`}
              className={`block text-sm text-bambu-gray mb-1 ${haConfigured ? '' : 'opacity-50'}`}
            >
              {t('haSelects.entity')}
            </label>
            {isEditing && entityId && (
              <div className="mb-2 text-xs text-bambu-gray">
                {t('haSelects.currentEntity')}: <span className="text-white font-mono">{entityId}</span>
              </div>
            )}
            {entitiesError && (
              <div className="p-3 mb-2 bg-red-100 dark:bg-red-500/20 rounded-lg text-sm text-red-700 dark:text-red-400">
                {(entitiesError as Error).message}
              </div>
            )}
            <div className="relative mb-2">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray" />
              <input
                id={`${idPrefix}-entity-search`}
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={t('haSelects.searchPlaceholder')}
                disabled={!haConfigured || !canSave || isPending}
                className="w-full pl-9 pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white disabled:opacity-50 disabled:cursor-not-allowed"
              />
            </div>
            <div
              className={`max-h-44 overflow-y-auto rounded-lg border border-bambu-dark-tertiary ${
                haConfigured ? '' : 'opacity-50'
              }`}
            >
              {!haConfigured && (
                <div className="p-3 text-sm text-bambu-gray">{t('haSelects.noEntities')}</div>
              )}
              {haConfigured && entitiesLoading && (
                <div className="flex items-center gap-2 p-3 text-sm text-bambu-gray">
                  <Loader2 className="w-4 h-4 animate-spin" />
                  {t('common.loading')}
                </div>
              )}
              {haConfigured && !entitiesLoading && filtered.length === 0 && (
                <div className="p-3 text-sm text-bambu-gray">{t('haSelects.noEntities')}</div>
              )}
              {haConfigured &&
                !entitiesLoading &&
                filtered.map((entity) => {
                  const preview = formatOptionsPreview(entity.options);
                  return (
                    <button
                      key={entity.entity_id}
                      type="button"
                      aria-pressed={entity.entity_id === entityId}
                      disabled={!canSave || isPending}
                      onClick={() => pickEntity(entity)}
                      className={`w-full text-left px-3 py-2 text-sm transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${
                        entity.entity_id === entityId
                          ? 'bg-bambu-green/20 text-bambu-green'
                          : 'text-white hover:bg-bambu-dark'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium truncate">{entity.friendly_name}</span>
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-bambu-dark-tertiary text-bambu-gray shrink-0">
                          {entity.domain}
                        </span>
                      </div>
                      <div className="text-xs text-bambu-gray truncate">
                        {entity.entity_id}
                        {entity.state !== null && ` — ${entity.state}`}
                      </div>
                      {preview && (
                        <div className="text-[11px] text-bambu-gray/80 truncate mt-0.5">{preview}</div>
                      )}
                    </button>
                  );
                })}
            </div>
          </div>

          <div>
            <label htmlFor={`${idPrefix}-name`} className="block text-sm text-bambu-gray mb-1">
              {t('haSelects.name')}
            </label>
            <input
              id={`${idPrefix}-name`}
              type="text"
              maxLength={100}
              value={name}
              disabled={!canSave || isPending}
              onChange={(e) => setName(e.target.value)}
              className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white disabled:opacity-50 disabled:cursor-not-allowed"
            />
          </div>

          <label className="flex items-center gap-3 cursor-pointer">
            <input
              type="checkbox"
              checked={showOnCard}
              disabled={!canSave || isPending}
              onChange={(e) => setShowOnCard(e.target.checked)}
              className="w-4 h-4 accent-bambu-green disabled:opacity-50 disabled:cursor-not-allowed"
            />
            <span className="text-sm text-white">{t('haSelects.showOnCard')}</span>
          </label>

          <label className="flex items-start gap-3 cursor-pointer">
            <input
              type="checkbox"
              checked={showInCamera}
              disabled={!canSave || isPending}
              onChange={(e) => setShowInCamera(e.target.checked)}
              className="w-4 h-4 mt-0.5 accent-bambu-green disabled:opacity-50 disabled:cursor-not-allowed"
            />
            <span>
              <span className="block text-sm text-white">{t('haSelects.showInCamera')}</span>
              <span className="block text-xs text-bambu-gray">{t('haSelects.showInCameraHint')}</span>
            </span>
          </label>

          <div className="flex items-center justify-between pt-2">
            {isEditing ? (
              <Button
                type="button"
                variant="danger"
                onClick={() => {
                  if (canDelete) deleteMutation.mutate();
                }}
                disabled={isPending || !canDelete}
              >
                {t('common.delete')}
              </Button>
            ) : (
              <span />
            )}
            <div className="flex items-center gap-2">
              <Button type="button" variant="secondary" onClick={onClose} disabled={isPending}>
                {t('common.cancel')}
              </Button>
              <Button type="submit" disabled={isPending || !canSave || (!haConfigured && !isEditing)}>
                {isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Save className="w-4 h-4" />}
                {t('common.save')}
              </Button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
