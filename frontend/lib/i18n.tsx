'use client';
import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { HI } from './translations.hi';

export type UiLanguage = 'en' | 'hi';
type Values = Record<string, string | number>;
const STORAGE_KEY = 'buddy.uiLanguage';

const Context = createContext<{ language: UiLanguage; setLanguage: (next: UiLanguage) => void }>({
  language: 'en',
  setLanguage: () => {},
});

export function LanguageProvider({ children }: { children: React.ReactNode }) {
  const [language, setState] = useState<UiLanguage>('en');

  useEffect(() => {
    try {
      if (window.localStorage.getItem(STORAGE_KEY) === 'hi') setState('hi');
    } catch {
      // Storage can be blocked; English is the default.
    }
  }, []);

  useEffect(() => { document.documentElement.lang = language; }, [language]);

  const setLanguage = useCallback((next: UiLanguage) => {
    setState(next);
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // The choice then lasts only for this visit.
    }
  }, []);

  return <Context.Provider value={{ language, setLanguage }}>{children}</Context.Provider>;
}

/** Translate by English source text. Anything without a translation stays English. */
export function useT() {
  const { language } = useContext(Context);
  return useCallback((text: string, values?: Values) => {
    let result = language === 'hi' ? HI[text] ?? text : text;
    for (const [name, value] of Object.entries(values || {})) result = result.replace(`{${name}}`, String(value));
    return result;
  }, [language]);
}

export function LanguageToggle() {
  const { language, setLanguage } = useContext(Context);
  const next = language === 'en' ? 'hi' : 'en';
  return (
    <button type="button" className="languageToggle" lang={next} onClick={() => setLanguage(next)}>
      {next === 'hi' ? 'हिंदी' : 'English'}
    </button>
  );
}
