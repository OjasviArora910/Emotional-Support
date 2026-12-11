import './globals.css';
import '@fontsource-variable/dm-sans';
import '@fontsource-variable/dm-sans/wght-italic.css';
import '@fontsource-variable/noto-sans-devanagari';
import type { Metadata } from 'next';
import { AuthProvider } from '../components/auth/AuthProvider';
import { LanguageProvider } from '../lib/i18n';
export const metadata: Metadata = { title: 'Buddy — A little space to talk', description: 'An AI emotional support companion. Internal testing only.' };
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) { return <html lang="en"><body><LanguageProvider><AuthProvider>{children}</AuthProvider></LanguageProvider></body></html>; }
