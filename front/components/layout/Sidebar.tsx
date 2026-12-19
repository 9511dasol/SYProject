'use client';

import { Suspense } from 'react';
import Link from 'next/link';
import { usePathname, useSearchParams } from 'next/navigation';
import { NAV_GROUPS } from '@/config/navigation';
import type { NavBadge, NavGroup, NavItem } from '@/types/navigation';
import { companyHref, isCompanyScoped, parseCompanyParam } from '@/lib/viewCompany';
import { useSession } from 'next-auth/react';
import SidebarProfile from '@/components/layout/SidebarProfile';

// ── 타입 ──────────────────────────────────────────────────────────────────────

interface SidebarProps {
  /** 모바일 서랍 열림 */
  open: boolean;
  onClose: () => void;
  /** 데스크톱 접힘 — 캔버스가 넓어야 하는 화면에서 공간을 돌려준다 */
  collapsed: boolean;
  onCollapse: () => void;
}

// ── 배지 스타일 맵 ────────────────────────────────────────────────────────────

const BADGE_STYLES: Record<NavBadge, string> = {
  NEW:  'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-400',
  SOON: 'bg-surface-2 text-fg-subtle',
  BETA: 'bg-amber-100 text-amber-700 dark:bg-amber-900/40 dark:text-amber-400',
};

const BADGE_STYLES_ACTIVE: Record<NavBadge, string> = {
  NEW:  'bg-white/25 text-white',
  SOON: 'bg-white/20 text-white/70',
  BETA: 'bg-white/25 text-white',
};

// ── 개별 네비게이션 아이템 ────────────────────────────────────────────────────

function NavItemRow({
  item,
  pathname,
  onClose,
  viewCompanyId,
}: {
  item: NavItem;
  pathname: string;
  onClose: () => void;
  /** dev 가 보고 있는 기업 — 업무 화면 링크에 이어 붙인다 */
  viewCompanyId?: number;
}) {
  const isActive = pathname === item.href || pathname.startsWith(`${item.href}/`);

  if (item.disabled) {
    return (
      <div
        title={item.description}
        className="group flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm font-medium
          text-fg-subtle cursor-not-allowed select-none"
      >
        <i className={`bx ${item.icon} text-[18px] shrink-0`} />
        <span className="flex-1 truncate">{item.label}</span>
        {item.badge && (
          <span className={`text-[10px] font-bold px-1.5 py-0.5 rounded-md tracking-wide ${BADGE_STYLES[item.badge]}`}>
            {item.badge}
          </span>
        )}
      </div>
    );
  }

  return (
    <Link
      href={viewCompanyId != null && isCompanyScoped(item.href) ? companyHref(item.href, viewCompanyId) : item.href}
      onClick={onClose}
      title={item.description}
      className={`group flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm transition-all duration-150
        ${
          isActive
            ? 'bg-blue-600 dark:bg-blue-500 font-semibold text-white! shadow-sm shadow-blue-600/30 dark:shadow-blue-500/20'
            : 'font-medium text-fg-muted hover:bg-surface-2 hover:text-fg'
        }`}
    >
      <i
        className={`bx ${item.icon} text-[18px] shrink-0 transition-transform duration-150
          ${isActive ? 'text-white!' : 'group-hover:scale-110'}`}
      />
      <span className={`flex-1 truncate ${isActive ? 'text-white!' : ''}`}>{item.label}</span>
      {item.badge && (
        <span
          className={`text-[10px] font-bold px-1.5 py-0.5 rounded-md tracking-wide
            ${isActive ? BADGE_STYLES_ACTIVE[item.badge] : BADGE_STYLES[item.badge]}`}
        >
          {item.badge}
        </span>
      )}
    </Link>
  );
}

// ── 메뉴 목록 ─────────────────────────────────────────────────────────────────

const DEV_HIDDEN_ITEMS = new Set(['admin-users']);

function NavGroups({
  groups,
  pathname,
  onClose,
  viewCompanyId,
}: {
  groups: readonly NavGroup[];
  pathname: string;
  onClose: () => void;
  viewCompanyId?: number;
}) {
  return (
    <>
      {groups.map((group) => (
        <div key={group.id}>
          {group.groupLabel && (
            <p className="text-[10px] font-semibold uppercase tracking-widest text-fg-subtle px-3 mb-1.5">
              {group.groupLabel}
            </p>
          )}
          <ul className="space-y-0.5">
            {group.items.map((item) => (
              <li key={item.id}>
                <NavItemRow item={item} pathname={pathname} onClose={onClose} viewCompanyId={viewCompanyId} />
              </li>
            ))}
          </ul>
        </div>
      ))}
    </>
  );
}

/** dev 가 업무 화면에서 고른 기업(?company=)을 다른 업무 화면 링크로 이어 준다 */
function NavGroupsWithCompany(props: { groups: readonly NavGroup[]; pathname: string; onClose: () => void }) {
  const searchParams = useSearchParams();
  const viewCompanyId = isCompanyScoped(props.pathname)
    ? parseCompanyParam(searchParams.get('company'))
    : undefined;
  return <NavGroups {...props} viewCompanyId={viewCompanyId} />;
}

// ── 사이드바 ──────────────────────────────────────────────────────────────────

export default function Sidebar({ open, onClose, collapsed, onCollapse }: SidebarProps) {
  const pathname = usePathname();
  const { data: session } = useSession();
  const role = session?.user.role;
  const visibleGroups = NAV_GROUPS.filter((group) => {
    if (group.devOnly) return role === 'dev';
    if (group.adminOnly) return role === 'admin' || role === 'dev';
    return true;
  }).map((group) =>
    // dev 의 사용자 관리는 '전체 계정 관리'(기업별 관리 가능)가 맡는다 — 같은 기능을 두 곳에 두지 않는다
    role === 'dev' ? { ...group, items: group.items.filter((i) => !DEV_HIDDEN_ITEMS.has(i.id)) } : group,
  );

  return (
    <>
      {/* 모바일 딤드 오버레이 — 아래 aside 와 같은 층이지만 DOM 상 먼저 오므로 뒤에 깔린다 */}
      <div
        aria-hidden
        onClick={onClose}
        className={`fixed inset-0 z-[var(--z-drawer)] bg-black/50 backdrop-blur-sm transition-opacity duration-300 lg:hidden
          ${open ? 'opacity-100 pointer-events-auto' : 'opacity-0 pointer-events-none'}`}
      />

      {/* 사이드바 본체 — 데스크톱에서 접으면 화면 밖으로 밀려나고, 본문 여백은
          AppShell 이 함께 줄인다 (헤더의 햄버거 버튼으로 다시 편다) */}
      <aside
        className={`fixed top-0 left-0 z-[var(--z-drawer)] h-full w-64
          bg-surface border-r border-border
          flex flex-col transition-transform duration-300 ease-in-out
          ${open ? 'translate-x-0' : '-translate-x-full'}
          ${collapsed ? 'lg:-translate-x-full' : 'lg:translate-x-0'}`}
      >
        {/* 로고 영역 — 로고 클릭 시 소개 페이지(홈)로 나간다 */}
        <div className="h-14 px-5 flex items-center gap-3 border-b border-border-soft shrink-0">
          <Link
            href="/"
            onClick={onClose}
            title="소개 페이지(홈)"
            className="flex items-center gap-3 min-w-0 group"
          >
            <span
              className="flex items-center justify-center w-8 h-8 rounded-xl
                bg-linear-to-br from-blue-600 to-indigo-600 shadow-sm shadow-blue-600/30 shrink-0
                group-hover:scale-105 transition-transform duration-150"
            >
              <i className="bx bx-line-chart text-white text-base" />
            </span>
            <span className="min-w-0">
              <span className="block text-sm font-bold text-fg leading-tight">마케팅 AI</span>
              <span className="block text-[10px] text-fg-subtle leading-tight tracking-wide">
                Analytics Platform
              </span>
            </span>
          </Link>

          {/* 모바일 닫기 버튼 */}
          <button
            onClick={onClose}
            aria-label="사이드바 닫기"
            className="ml-auto flex items-center justify-center w-7 h-7 rounded-lg
              text-fg-subtle hover:text-fg hover:bg-surface-2 transition-colors lg:hidden"
          >
            <i className="bx bx-x text-lg" />
          </button>

          {/* 데스크톱 접기 버튼 — 다시 펴는 길은 헤더의 햄버거 버튼이다 */}
          <button
            onClick={onCollapse}
            aria-label="사이드바 접기"
            title="사이드바 접기"
            className="ml-auto hidden lg:flex items-center justify-center w-7 h-7 rounded-lg
              text-fg-subtle hover:text-fg hover:bg-surface-2 transition-colors"
          >
            <i className="bx bx-chevrons-left text-lg" />
          </button>
        </div>

        {/* 네비게이션 */}
        <nav className="flex-1 overflow-y-auto px-3 py-4 space-y-5 scrollbar-hide">
          {role === 'dev' ? (
            // 주소(?company=)를 읽으므로 Suspense 안에 — 읽기 전에는 기업 없는 링크로 그린다
            <Suspense fallback={<NavGroups groups={visibleGroups} pathname={pathname} onClose={onClose} />}>
              <NavGroupsWithCompany groups={visibleGroups} pathname={pathname} onClose={onClose} />
            </Suspense>
          ) : (
            <NavGroups groups={visibleGroups} pathname={pathname} onClose={onClose} />
          )}
        </nav>

        {/* 하단 프로필 영역 */}
        <SidebarProfile />
      </aside>
    </>
  );
}
