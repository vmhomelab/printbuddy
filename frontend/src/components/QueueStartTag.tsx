import { CalendarClock, Hand, ListOrdered, Printer, Zap } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { formatTimeOnly, type TimeFormat } from '../utils/date';
import type { QueueStart } from '../utils/queueStart';

/** When a queued print starts: a strip above the row on phones, a block beside it otherwise. */
export function QueueStartTag({ start, now, timeFormat }: { start: QueueStart; now: number; timeFormat?: TimeFormat }) {
  const { t, i18n } = useTranslation();
  // The weekday stands next to translated words, so it follows the app's language;
  // the browser still picks the region, which decides between 2/1 and 1/2.
  const locale = navigator.languages.find((l) => l.split('-')[0] === i18n.language?.split('-')[0]) ?? i18n.language;
  const look = {
    now: { color: 'bg-status-ok text-gray-950', icon: Zap, label: t('printModal.asap') },
    queued: { color: 'bg-bambu-dark-tertiary text-white', icon: ListOrdered, label: t('printModal.queue') },
    scheduled: { color: 'bg-blue-400 text-gray-950', icon: CalendarClock, label: t('queue.start.scheduled') },
    late: { color: 'bg-orange-500 text-gray-950', icon: CalendarClock, label: t('queue.start.late') },
    manual: { color: 'bg-orange-500 text-gray-950', icon: Hand, label: t('queue.start.manual') },
    unassigned: { color: 'bg-orange-500 text-gray-950', icon: Printer, label: t('queue.filter.unassigned') },
  }[start.kind];
  const Icon = look.icon;

  const day = (at: Date) => {
    const days = Math.round((new Date(at).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 86_400_000);
    if (days === 0) return t('common.today');
    if (days === 1) return t('common.tomorrow');
    return at.toLocaleDateString(locale, { weekday: 'short', day: 'numeric', month: 'numeric' });
  };
  const time = start.at && formatTimeOnly(start.at, timeFormat);
  const big =
    start.kind === 'queued' ? `#${start.place}`
    : start.kind === 'manual' || start.kind === 'unassigned' ? null
    : time;
  const small =
    start.kind === 'now' ? t('queue.start.whenFree')
    : start.kind === 'manual' ? t('queue.start.pressPlay')
    : start.at && start.kind !== 'unassigned' ? day(start.at)
    : null;
  // A time on a manual item is only a "not before": it still waits for a press.
  const notBefore = start.kind === 'manual' && start.at ? `${day(start.at)} ${time}` : null;

  return (
    <div
      data-testid="queue-start"
      data-start={start.kind}
      className={`flex flex-shrink-0 items-center gap-x-2 rounded-t-[11px] px-3 py-1 font-semibold leading-tight sm:w-[9.5rem] sm:flex-col sm:justify-center sm:rounded-l-[11px] sm:rounded-tr-none sm:py-2 sm:text-center ${look.color}`}
    >
      <span className="flex items-center gap-1 text-xs sm:text-sm">
        <Icon className="h-3.5 w-3.5 flex-shrink-0 sm:h-4 sm:w-4" />
        {look.label}
      </span>
      {small && <span className="text-xs font-medium">{small}</span>}
      {big && <span className="text-sm tabular-nums sm:text-xl">{big}</span>}
      {notBefore && <span className="text-xs font-medium tabular-nums opacity-80">{notBefore}</span>}
    </div>
  );
}
