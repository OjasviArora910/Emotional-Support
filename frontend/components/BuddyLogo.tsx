import Link from 'next/link';

export function BuddyLogo({ compact = false }: { compact?: boolean }) {
  return (
    <Link
      className={compact ? 'brand brandCompact' : 'brand'}
      href="/"
      style={{ gap: compact ? 6 : 8, minHeight: compact ? 40 : 54 }}
    >
      <svg
        aria-hidden="true"
        focusable="false"
        width={22}
        height={24}
        viewBox="0 0 22 24"
        fill="none"
        stroke="#6F8F7B"
        strokeWidth={1.4}
        strokeLinecap="round"
        strokeLinejoin="round"
        style={{ flex: 'none' }}
      >
        {/* Ears and face */}
        <path d="M4.2 6.3a2.8 2.8 0 1 1 3.7-3.5m6.2 0a2.8 2.8 0 1 1 3.7 3.5" />
        <ellipse cx="11" cy="8.4" rx="7.4" ry="6.2" />
        <path d="M8 8.1h.1m5.8 0h.1m-4.4 2.6q1.4 1.6 2.8 0" />
        {/* Seated body and paws */}
        <path d="M6.9 13.6C5.1 14.5 4 16 3.6 17.5m11.5-3.9c1.8.9 2.9 2.4 3.3 3.9M7.9 21.3q3.1 1.6 6.2 0" />
        <ellipse cx="5" cy="20.1" rx="3.3" ry="2.8" transform="rotate(20 5 20.1)" />
        <ellipse cx="17" cy="20.1" rx="3.3" ry="2.8" transform="rotate(-20 17 20.1)" />
      </svg>
      <span className="brandWordmark">Buddy</span>
    </Link>
  );
}
