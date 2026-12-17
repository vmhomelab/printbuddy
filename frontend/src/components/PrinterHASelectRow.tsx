import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { SlidersHorizontal } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { api } from '../api/client';
import type { PrinterHASelectState } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';

/**
 * Controllable Home Assistant `select.*` / `input_select.*` entities bound to
 * a printer, rendered on the printer card (`PrinterHASelectRow`) and inside
 * camera headers (`CameraHASelectControls`).
 */

// Sentinel used when an entity is unreachable, unset ("unknown"), or currently
// holding a state outside its option list; avoids colliding with a real option.
const UNSET_VALUE = '__printbuddy_ha_select_unset__';

interface Props {
  printerId: number;
}

interface CameraProps {
  printerId: number;
  compact?: boolean;
}

function useHASelectControls(printerId: number, surface: 'card' | 'camera') {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const [pendingIds, setPendingIds] = useState<Set<number>>(() => new Set());

  const canRead = hasPermission('smart_plugs:read');
  const canControl = hasPermission('smart_plugs:control');

  const { data: selects } = useQuery({
    queryKey: ['haSelectStates', printerId, surface],
    queryFn: () => api.getHASelectStates(printerId, surface),
    enabled: printerId > 0 && canRead,
    refetchInterval: 15000,
  });

  const chooseMutation = useMutation({
    mutationFn: ({ id, option }: { id: number; option: string }) =>
      api.chooseHASelectOption(id, option),
    onMutate: ({ id }) => {
      setPendingIds((prev) => {
        const next = new Set(prev);
        next.add(id);
        return next;
      });
    },
    onSuccess: (updated, variables) => {
      queryClient.setQueriesData<PrinterHASelectState[]>(
        { queryKey: ['haSelectStates', printerId] },
        (prev) => prev?.map((item) => (item.id === updated.id ? updated : item))
      );
      queryClient.invalidateQueries({ queryKey: ['haSelectStates', printerId] });
      queryClient.invalidateQueries({ queryKey: ['haSelects'] });
      showToast(
        t('haSelects.toast.selected', {
          name: updated.name,
          option: updated.state ?? variables.option,
        }),
        'success'
      );
    },
    onError: (err: Error) => {
      showToast(err.message || t('haSelects.toast.selectFailed'), 'error');
    },
    onSettled: (_data, _error, variables) => {
      setPendingIds((prev) => {
        if (!prev.has(variables.id)) return prev;
        const next = new Set(prev);
        next.delete(variables.id);
        return next;
      });
    },
  });

  const handleChange = (item: PrinterHASelectState, nextOption: string) => {
    if (nextOption === UNSET_VALUE || nextOption === item.state) return;
    chooseMutation.mutate({ id: item.id, option: nextOption });
  };

  const titleFor = (item: PrinterHASelectState): string => {
    if (!canControl) return t('haSelects.noControl');
    if (!item.reachable) return `${item.entity_id} — ${t('haSelects.unavailable')}`;
    if (item.options.length === 0) return `${item.entity_id} — ${t('haSelects.noOptions')}`;
    return `${item.name} (${item.entity_id})`;
  };

  return { selects, canControl, pendingIds, handleChange, titleFor, t };
}

function selectValue(item: PrinterHASelectState): { value: string; showPlaceholder: boolean } {
  if (item.reachable && item.state !== null && item.options.includes(item.state)) {
    return { value: item.state, showPlaceholder: false };
  }
  return { value: UNSET_VALUE, showPlaceholder: true };
}

export function PrinterHASelectRow({ printerId }: Props) {
  const { selects, canControl, pendingIds, handleChange, titleFor, t } = useHASelectControls(
    printerId,
    'card'
  );

  if (!selects?.length) return null;

  return (
    <div className="flex items-center gap-2 mt-2">
      <SlidersHorizontal className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] text-bambu-green flex-shrink-0" />
      <span className="text-xs text-bambu-gray">{t('haSelects.label')}</span>
      <div className="h-[2px] w-5 bg-bambu-dark-tertiary/50" />
      <div className="flex flex-wrap items-center gap-1.5">
        {selects.map((item) => {
          const isPending = pendingIds.has(item.id);
          const disabled = !canControl || !item.reachable || item.options.length === 0 || isPending;
          const { value, showPlaceholder } = selectValue(item);
          const placeholder = !item.reachable
            ? t('haSelects.unavailable')
            : item.state ?? t('haSelects.selectOption');
          return (
            <label
              key={item.id}
              title={titleFor(item)}
              className="inline-flex items-center gap-1.5 px-2 py-0.5 text-xs rounded bg-bambu-dark-tertiary text-bambu-gray"
            >
              <span>{item.name}</span>
              <select
                aria-label={item.name}
                value={value}
                disabled={disabled}
                onChange={(e) => handleChange(item, e.target.value)}
                className="bg-bambu-dark border border-bambu-dark-tertiary rounded px-1.5 py-0.5 text-xs text-white focus:outline-none focus:border-bambu-green disabled:opacity-50 disabled:cursor-not-allowed max-w-[160px]"
              >
                {showPlaceholder && (
                  <option value={UNSET_VALUE} disabled>
                    {placeholder}
                  </option>
                )}
                {item.options.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            </label>
          );
        })}
      </div>
    </div>
  );
}

export function CameraHASelectControls({ printerId, compact = false }: CameraProps) {
  const { selects, canControl, pendingIds, handleChange, titleFor, t } = useHASelectControls(
    printerId,
    'camera'
  );

  if (!selects?.length) return null;

  return (
    <div className={`flex items-center gap-1 no-drag ${compact ? 'min-w-0 overflow-x-auto' : ''}`}>
      {selects.map((item) => {
        const isPending = pendingIds.has(item.id);
        const disabled = !canControl || !item.reachable || item.options.length === 0 || isPending;
        const { value, showPlaceholder } = selectValue(item);
        const placeholder = !item.reachable
          ? t('haSelects.unavailable')
          : item.state ?? item.name;
        return (
          <select
            key={item.id}
            aria-label={item.name}
            title={titleFor(item)}
            value={value}
            disabled={disabled}
            onMouseDown={(e) => e.stopPropagation()}
            onTouchStart={(e) => e.stopPropagation()}
            onChange={(e) => handleChange(item, e.target.value)}
            className={`bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded text-xs text-white focus:outline-none focus:border-bambu-green disabled:opacity-50 disabled:cursor-not-allowed truncate ${
              compact ? 'px-1.5 py-0.5 max-w-[110px] shrink-0' : 'px-2 py-1 max-w-[160px]'
            }`}
          >
            {showPlaceholder && (
              <option value={UNSET_VALUE} disabled>
                {placeholder}
              </option>
            )}
            {item.options.map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>
        );
      })}
    </div>
  );
}
