import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, CheckCircle, Cloud, Loader2, XCircle } from 'lucide-react';
import { api } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { Button } from './Button';
import { Card, CardContent, CardHeader } from './Card';
import { Toggle } from './Toggle';

// The API shows a stored secret as this placeholder and never returns its value.
const SECRET_PLACEHOLDER = '********';

const inputClass =
  'w-full h-10 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none disabled:opacity-50';

export function GoogleDriveBackupCard() {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const { isAdmin } = useAuth();

  const { data: settings } = useQuery({ queryKey: ['settings'], queryFn: api.getSettings });
  const [clientId, setClientId] = useState<string | null>(null);
  const [clientSecret, setClientSecret] = useState('');
  const [refreshToken, setRefreshToken] = useState('');
  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null);

  const secretsSet =
    settings?.gdrive_client_secret === SECRET_PLACEHOLDER && settings?.gdrive_refresh_token === SECRET_PLACEHOLDER;
  const shownClientId = clientId ?? settings?.gdrive_client_id ?? '';

  const fail = (e: unknown) =>
    showToast(t('backup.failedToSave', { message: e instanceof Error ? e.message : 'Unknown error' }), 'error');

  const saveMutation = useMutation({
    mutationFn: () =>
      // A blank secret field means "keep the stored one": only typed values are sent.
      api.updateSettings({
        gdrive_client_id: shownClientId.trim(),
        ...(clientSecret ? { gdrive_client_secret: clientSecret.trim() } : {}),
        ...(refreshToken ? { gdrive_refresh_token: refreshToken.trim() } : {}),
      }),
    onSuccess: () => {
      setClientId(null);
      setClientSecret('');
      setRefreshToken('');
      setTestResult(null);
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      showToast(t('backup.settingsSaved'));
    },
    onError: fail,
  });

  const toggleMutation = useMutation({
    mutationFn: (enabled: boolean) => api.updateSettings({ gdrive_backup_enabled: enabled }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      showToast(t('backup.settingsSaved'));
    },
    onError: fail,
  });

  const testMutation = useMutation({
    mutationFn: api.testGoogleDriveBackup,
    onSuccess: setTestResult,
    onError: (e) => setTestResult({ success: false, message: e instanceof Error ? e.message : 'Unknown error' }),
  });

  const configured = !!settings?.gdrive_client_id && secretsSet;

  return (
    <Card id="card-backup-gdrive">
      <CardHeader>
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Cloud className="w-5 h-5 text-gray-400" />
            <h2 className="text-lg font-semibold text-white">{t('backup.gdrive.title')}</h2>
          </div>
          <Toggle
            checked={settings?.gdrive_backup_enabled ?? false}
            disabled={!isAdmin || !configured}
            onChange={(checked) => toggleMutation.mutate(checked)}
          />
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <p className="text-sm text-bambu-gray">{t('backup.gdrive.description')}</p>
        <p className="text-xs text-bambu-gray-light">{t('backup.gdrive.setup')}</p>
        <div className="flex gap-2 text-xs text-yellow-400">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>{t('backup.gdrive.warning')}</span>
        </div>
        {!isAdmin && <p className="text-xs text-bambu-gray">{t('settings.adminOnlySetting')}</p>}

        <div>
          <label className="block text-sm text-bambu-gray mb-1" htmlFor="gdrive-client-id">
            {t('backup.gdrive.clientId')}
          </label>
          <input
            id="gdrive-client-id"
            type="text"
            autoComplete="off"
            value={shownClientId}
            onChange={(e) => setClientId(e.target.value)}
            disabled={!isAdmin}
            className={inputClass}
          />
        </div>
        <div>
          <label className="block text-sm text-bambu-gray mb-1" htmlFor="gdrive-client-secret">
            {t('backup.gdrive.clientSecret')}
          </label>
          <input
            id="gdrive-client-secret"
            type="password"
            autoComplete="off"
            value={clientSecret}
            placeholder={secretsSet ? t('backup.gdrive.secretSet') : ''}
            onChange={(e) => setClientSecret(e.target.value)}
            disabled={!isAdmin}
            className={inputClass}
          />
        </div>
        <div>
          <label className="block text-sm text-bambu-gray mb-1" htmlFor="gdrive-refresh-token">
            {t('backup.gdrive.refreshToken')}
          </label>
          <input
            id="gdrive-refresh-token"
            type="password"
            autoComplete="off"
            value={refreshToken}
            placeholder={secretsSet ? t('backup.gdrive.secretSet') : ''}
            onChange={(e) => setRefreshToken(e.target.value)}
            disabled={!isAdmin}
            className={inputClass}
          />
        </div>

        <div className="flex items-center gap-2">
          <Button onClick={() => saveMutation.mutate()} disabled={!isAdmin || saveMutation.isPending}>
            {t('backup.gdrive.save')}
          </Button>
          <Button
            variant="secondary"
            onClick={() => testMutation.mutate()}
            disabled={!isAdmin || !configured || testMutation.isPending}
          >
            {testMutation.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
            {testMutation.isPending ? t('backup.gdrive.testing') : t('backup.gdrive.test')}
          </Button>
        </div>

        {testResult && (
          <div
            role="status"
            className={`flex gap-2 text-sm ${testResult.success ? 'text-bambu-green' : 'text-red-400'}`}
          >
            {testResult.success ? (
              <CheckCircle className="w-4 h-4 shrink-0" />
            ) : (
              <XCircle className="w-4 h-4 shrink-0" />
            )}
            <span>{testResult.message}</span>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
