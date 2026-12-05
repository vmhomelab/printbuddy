/**
 * Tests for ThemeContext: Printbuddy defaults and system theme detection.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, renderHook, act, screen } from '@testing-library/react';
import { ThemeProvider, useTheme } from '../../contexts/ThemeContext';
import { useChristmasVariant } from '../../hooks/useIsChristmasStyle';
import { AuthProvider } from '../../contexts/AuthContext';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

// Helper to create a controllable matchMedia mock for individual tests
function mockMatchMedia(prefersDark: boolean) {
  let listener: ((e: MediaQueryListEvent) => void) | null = null;

  const mql = {
    matches: prefersDark,
    media: '(prefers-color-scheme: dark)',
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: (_event: string, cb: (e: MediaQueryListEvent) => void) => {
      listener = cb;
    },
    removeEventListener: () => {},
    dispatchEvent: () => true,
  };

  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: () => mql,
  });

  return {
    /** Simulate an OS theme change event */
    fireChange: (dark: boolean) => {
      mql.matches = dark;
      if (listener) {
        listener({ matches: dark } as MediaQueryListEvent);
      }
    },
  };
}

function wrapper({ children }: { children: ReactNode }) {
  // ThemeProvider now calls useAuth() internally to gate its initial
  // api.getSettings() fetch (GHSA-r2qv login-page-quiet fix), so we
  // need AuthProvider in the tree. QueryClientProvider is required by
  // any AuthProvider descendant that calls useQuery (none here, but
  // AuthProvider itself uses ``api.request`` via getAuthStatus).
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <ThemeProvider>{children}</ThemeProvider>
      </AuthProvider>
    </QueryClientProvider>
  );
}

function ThemeProbe() {
  const theme = useTheme();
  return (
    <div
      data-testid="theme-probe"
      data-mode={theme.mode}
      data-dark-accent={theme.darkAccent}
      data-light-accent={theme.lightAccent}
    />
  );
}

describe('ThemeProvider defaults', () => {
  beforeEach(() => {
    vi.mocked(localStorage.getItem).mockReturnValue(null);
    vi.mocked(localStorage.setItem).mockClear();
    vi.mocked(localStorage.removeItem).mockClear();
    document.documentElement.className = '';
    mockMatchMedia(false);
  });

  // Tests below stub stored theme values; don't let them leak into later suites
  afterEach(() => {
    vi.mocked(localStorage.getItem).mockReturnValue(null);
  });

  it('starts new browser installs in dark mode with turquoise accents', () => {
    render(<ThemeProbe />, { wrapper });

    const probe = screen.getByTestId('theme-probe');
    expect(probe).toHaveAttribute('data-mode', 'dark');
    expect(probe).toHaveAttribute('data-dark-accent', 'teal');
    expect(probe).toHaveAttribute('data-light-accent', 'teal');
    expect(document.documentElement).toHaveClass('dark');
    expect(document.documentElement).toHaveClass('accent-teal');
  });

  it('keeps the Christmas theme opt-in for new installs', () => {
    render(<ThemeProbe />, { wrapper });

    const root = document.documentElement;
    expect(root).toHaveClass('style-vibrant');
    expect(root).toHaveClass('bg-cool');
    expect(root).not.toHaveClass('style-christmas');
    expect(root).not.toHaveClass('bg-christmas');
    expect(root).not.toHaveClass('accent-christmas');
  });

  it('applies the realistic Christmas style on top of the simple one', () => {
    vi.mocked(localStorage.getItem).mockImplementation((key: string) => (key === 'dark-style' ? 'christmas-realistic' : null));
    render(<ThemeProbe />, { wrapper });

    const root = document.documentElement;
    expect(root).toHaveClass('style-christmas');
    expect(root).toHaveClass('style-christmas-realistic');
  });

  it('picks the Christmas variant of the mode the system theme resolves to', () => {
    const stored: Record<string, string> = { 'theme-mode': 'system', 'dark-style': 'christmas-realistic', 'light-style': 'classic' };
    vi.mocked(localStorage.getItem).mockImplementation((key: string) => stored[key] ?? null);
    const { fireChange } = mockMatchMedia(true);

    const { result } = renderHook(() => useChristmasVariant(), { wrapper });
    expect(result.current).toBe('realistic');

    act(() => fireChange(false));
    expect(result.current).toBeNull();
  });
});

describe('ThemeContext', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.className = '';
  });

  describe('systemPreference initialization', () => {
    it('initializes systemPreference as dark when OS prefers dark', () => {
      mockMatchMedia(true);

      const { result } = renderHook(() => useTheme(), { wrapper });

      // When mode is system, resolvedMode should follow OS preference
      act(() => result.current.setMode('system'));
      expect(result.current.resolvedMode).toBe('dark');
    });

    it('initializes systemPreference as light when OS prefers light', () => {
      mockMatchMedia(false);

      const { result } = renderHook(() => useTheme(), { wrapper });

      act(() => result.current.setMode('system'));
      expect(result.current.resolvedMode).toBe('light');
    });
  });

  describe('matchMedia change event', () => {
    it('updates systemPreference when OS theme changes', () => {
      const { fireChange } = mockMatchMedia(false);

      const { result } = renderHook(() => useTheme(), { wrapper });
      act(() => result.current.setMode('system'));

      expect(result.current.resolvedMode).toBe('light');

      act(() => fireChange(true));
      expect(result.current.resolvedMode).toBe('dark');

      act(() => fireChange(false));
      expect(result.current.resolvedMode).toBe('light');
    });
  });

  describe('resolvedMode', () => {
    it('follows explicit mode when mode is dark', () => {
      mockMatchMedia(false);

      const { result } = renderHook(() => useTheme(), { wrapper });
      act(() => result.current.setMode('dark'));

      expect(result.current.resolvedMode).toBe('dark');
    });

    it('follows explicit mode when mode is light', () => {
      mockMatchMedia(true);

      const { result } = renderHook(() => useTheme(), { wrapper });
      act(() => result.current.setMode('light'));

      expect(result.current.resolvedMode).toBe('light');
    });

    it('follows systemPreference when mode is system', () => {
      const { fireChange } = mockMatchMedia(true);

      const { result } = renderHook(() => useTheme(), { wrapper });
      act(() => result.current.setMode('system'));

      expect(result.current.resolvedMode).toBe('dark');

      act(() => fireChange(false));
      expect(result.current.resolvedMode).toBe('light');
    });

    it('ignores OS changes when mode is explicit', () => {
      const { fireChange } = mockMatchMedia(false);

      const { result } = renderHook(() => useTheme(), { wrapper });
      act(() => result.current.setMode('dark'));

      act(() => fireChange(true));
      expect(result.current.resolvedMode).toBe('dark');
    });
  });

  describe('document root dark class', () => {
    it('adds dark class when mode is system and OS prefers dark', () => {
      mockMatchMedia(true);

      const { result } = renderHook(() => useTheme(), { wrapper });
      act(() => result.current.setMode('system'));

      expect(document.documentElement.classList.contains('dark')).toBe(true);
    });

    it('removes dark class when mode is system and OS prefers light', () => {
      mockMatchMedia(false);

      const { result } = renderHook(() => useTheme(), { wrapper });
      act(() => result.current.setMode('system'));

      expect(document.documentElement.classList.contains('dark')).toBe(false);
    });

    it('adds dark class when mode is explicitly dark', () => {
      mockMatchMedia(false);

      const { result } = renderHook(() => useTheme(), { wrapper });
      act(() => result.current.setMode('dark'));

      expect(document.documentElement.classList.contains('dark')).toBe(true);
    });
  });

  describe('toggleMode', () => {
    it('cycles dark → light → system → dark', () => {
      mockMatchMedia(false);
      localStorage.setItem('theme-mode', 'dark');

      const { result } = renderHook(() => useTheme(), { wrapper });

      expect(result.current.mode).toBe('dark');

      act(() => result.current.toggleMode());
      expect(result.current.mode).toBe('light');

      act(() => result.current.toggleMode());
      expect(result.current.mode).toBe('system');

      act(() => result.current.toggleMode());
      expect(result.current.mode).toBe('dark');
    });
  });
});
