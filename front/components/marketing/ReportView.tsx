'use client';

import { useMemo, useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import MediaShareBars from '@/components/charts/MediaShareBars';
import TrendChart from '@/components/charts/TrendChart';
import CommentSection from '@/components/marketing/CommentSection';
import RowEditorModal from '@/components/marketing/RowEditorModal';
import ActionBanner from '@/components/marketing/report/ActionBanner';
import ActionSuggestions from '@/components/marketing/report/ActionSuggestions';
import ChangeFactorCard from '@/components/marketing/report/ChangeFactorCard';
import { buildActionSuggestions } from '@/components/marketing/report/actions';
import DailyTable from '@/components/marketing/report/DailyTable';
import KpiGrid from '@/components/marketing/report/KpiGrid';
import PeriodCompareTable from '@/components/marketing/report/PeriodCompareTable';
import ReportTabs from '@/components/marketing/report/ReportTabs';
import SummaryTable from '@/components/marketing/report/SummaryTable';
import Alert from '@/components/ui/Alert';
import Button from '@/components/ui/Button';
import { useToast } from '@/components/providers/ToastProvider';
import { usePendingRows } from '@/hooks/usePendingRows';
import { mergeDailyTotals, toTrendPoints } from '@/lib/chartData';
import { updateComment } from '@/lib/marketingClient';
import { MEDIA_ORDER, mediaLabel, orderedMediaKeys } from '@/lib/marketingMeta';
import { displayRowToForm, emptyRowForm, hasAnyMetric } from '@/lib/marketingMetrics';
import type { MediaDailyRow, ReportData, RowFormData } from '@/types/marketing';

interface ReportViewProps {
  data: ReportData;
  onClose?: () => void;
  /** true 면 행 추가·수정·삭제와 DB 저장이 가능해진다 */
  editable?: boolean;
  year?: number;
  month?: number;
  onRefresh?: () => void;
  /** false 면 다른 화면으로 가는 바로가기를 숨긴다 (dev 의 기업 열람) */
  showShortcuts?: boolean;
}

type EditorState = { mode: 'edit' | 'add'; data: RowFormData } | null;

const SUMMARY_TAB = 'summary';

/**
 * 기간 하나의 분석 리포트 — 요약 탭 + 매체별 일별 탭.
 *
 * 이 파일은 껍데기다. 실제 일은 나눠져 있다:
 *   - 미저장 편집 상태머신 → hooks/usePendingRows.ts
 *   - 파생지표 계산        → lib/marketingMetrics.ts
 *   - 표·모달·배지         → components/marketing/report/*
 */
export default function ReportView({
  data,
  onClose,
  editable = false,
  year,
  month,
  onRefresh,
  showShortcuts = true,
}: ReportViewProps) {
  // editable 이면 데이터가 없는 매체도 탭으로 띄운다 — 첫 행을 추가할 자리가 필요하다
  const mediaTabs = editable ? MEDIA_ORDER : orderedMediaKeys(data.daily);

  const [activeTab, setActiveTab] = useState<string>(SUMMARY_TAB);
  const [editor, setEditor] = useState<EditorState>(null);
  const { toast } = useToast();

  const pendingRows = usePendingRows(data.daily, onRefresh);

  // 요약 탭 추이는 서버가 준 원본만 본다 — 옆의 매체별 현황 표(by_media)와 같은 기준이라
  // 미저장 편집 때문에 그래프와 표의 합계가 서로 어긋나는 일이 없다
  const totalTrend = useMemo(() => mergeDailyTotals(data.daily), [data.daily]);
  // 평소 범위 띠(기능 B) — 추이 차트가 가진 지표(광고비·클릭)만. 매출은 차트에 없다.
  const usualBands = useMemo(() => {
    const bandOf = (metric: 'cost' | 'clicks') =>
      data.usual_range?.find((r) => r.metric === metric)?.band;
    return { cost: bandOf('cost'), clicks: bandOf('clicks') };
  }, [data.usual_range]);

  // 배너(건수)와 카드(목록)가 같은 결과를 봐야 한다 — 한 번만 계산해서 둘에 나눠 준다
  const suggestions = useMemo(() => buildActionSuggestions(data), [data]);
  const actionSectionRef = useRef<HTMLDivElement>(null);

  const comment = useMutation({
    mutationFn: (force: boolean = false) => updateComment(year!, month!, force),
    onSuccess: (res) => {
      onRefresh?.();
      // 코멘트 박스는 화면 어딘가에서 조용히 내용만 바뀐다 — 토스트가 없으면
      // 버튼을 눌러도 아무 일이 없었던 것처럼 보여서 사용자가 계속 다시 누른다
      toast(
        'success',
        res?.cached ? '실적이 그대로라 기존 코멘트를 유지했습니다.' : 'AI 코멘트를 새로 만들었습니다.',
      );
    },
  });

  const handleCommit = async () => {
    const { saved, failed } = await pendingRows.commit();
    if (failed === 0) toast('success', `변경한 ${saved}건을 DB에 저장했습니다.`);
    else if (saved > 0) toast('error', `${saved}건 저장, ${failed}건 실패했습니다.`);
    else toast('error', `${failed}건을 저장하지 못했습니다.`);
  };

  // 서버가 저장된 코멘트를 그대로 돌려줬다 = 실적이 그대로라 AI 를 부르지 않았다.
  // 버튼을 눌렀는데 아무 일도 안 일어난 것처럼 보이면 사용자는 계속 다시 누른다.
  const reusedExisting = comment.data?.cached === true;

  const handleTabChange = (tab: string) => {
    setActiveTab(tab);
    // 탭을 옮기면 코멘트 생성 오류는 지운다 (그 탭에서만 의미 있는 메시지)
    comment.reset();
  };

  const openEdit = (tab: string, row: MediaDailyRow) => {
    setEditor({ mode: 'edit', data: displayRowToForm(row, tab) });
  };

  const openAdd = (tab: string) => {
    // 기본 날짜는 오늘이지만, 지난 달 리포트에서는 오늘이 그 달 밖이라
    // 입력칸의 min·max 에 걸려 브라우저가 저장을 막는다(원인은 안 알려준다).
    // 보고 있는 기간을 벗어나면 그 달 1일로 맞춘다.
    const today = new Date().toISOString().slice(0, 10);
    const inPeriod =
      !year || !month || today.startsWith(`${year}-${String(month).padStart(2, '0')}`);
    const fallback = year && month ? `${year}-${String(month).padStart(2, '0')}-01` : today;
    setEditor({ mode: 'add', data: emptyRowForm(tab, inPeriod ? today : fallback) });
  };

  const hasDiff = Object.values(data.diff ?? {}).some(
    (d) => d.added.length + d.updated.length > 0,
  );

  // DB 저장에 일부 실패하면 무엇이 남았는지 알려준다 — 다시 누르면 실패분만 재시도된다
  const commitFailureMessage =
    pendingRows.failures.length > 0
      ? `${pendingRows.failures.length}건을 저장하지 못했습니다: ` +
        pendingRows.failures.map((f) => `${f.campaignType} ${f.date}`).join(', ')
      : null;

  return (
    <>
      {editor && (
        <RowEditorModal
          mode={editor.mode}
          initialData={editor.data}
          year={year}
          month={month}
          onClose={() => setEditor(null)}
          onSubmit={async (formData) => {
            pendingRows.stage(formData);
            setEditor(null);
          }}
        />
      )}

      <div className="mt-6 rounded-2xl bg-surface shadow-card border border-border overflow-hidden">
        {/* 리포트 헤더 */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-border bg-surface-2/40 gap-3">
          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <i className="bx bx-bar-chart-alt-2 text-xl text-primary shrink-0" />
            <span className="font-semibold text-fg">{data.period} 분석 리포트</span>
            {hasDiff && <span className="badge badge-warn shrink-0">DB 반영됨</span>}
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {editable && pendingRows.pendingCount > 0 && (
              <Button
                size="sm"
                onClick={handleCommit}
                isLoading={pendingRows.isCommitting}
              >
                {!pendingRows.isCommitting && <i className="bx bx-save text-base" />}
                DB 저장
                <span className="bg-white/20 text-[10px] font-bold px-1.5 py-0.5 rounded-full leading-none">
                  {pendingRows.pendingCount}
                </span>
              </Button>
            )}
            {onClose && (
              <button
                onClick={onClose}
                className="text-fg-subtle hover:text-fg transition-colors"
                aria-label="닫기"
              >
                <i className="bx bx-x text-xl" />
              </button>
            )}
          </div>
        </div>

        <ReportTabs
          mediaTabs={mediaTabs}
          activeTab={activeTab}
          onChange={handleTabChange}
          diff={data.diff}
          pendingCountOf={pendingRows.tabPendingCount}
        />

        <div className="p-5 space-y-5">
          {commitFailureMessage && <Alert>{commitFailureMessage}</Alert>}

          {activeTab === SUMMARY_TAB ? (
            /*
             * 배치 순서가 곧 우선순위다. 예전에는 액션 제안이 네 번째, AI 코멘트가 맨
             * 끝(그것도 접힌 채)이라 "무엇을 해야 하는지"를 스크롤 끝에서야 만났다.
             * 지금은 경고 배너 → 지표 요약 → 할 일(제안·코멘트) → 근거(차트·표) 순이다.
             */
            <>
              <ActionBanner
                items={suggestions}
                onJump={() =>
                  actionSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                }
              />

              <KpiGrid
                total={data.total}
                mom={data.compare_mom?.total}
                yoy={data.compare_yoy?.total}
                usualRange={data.usual_range}
              />

              {/* KPI 가 "얼마나" 변했는지라면 이 카드는 "어디서" 변했는지다 — 바로 아래에 둔다.
                  비교 달 데이터가 없으면(분해 없음) 그리지 않는다. */}
              <ChangeFactorCard
                mom={data.compare_mom}
                yoy={data.compare_yoy}
                currentLabel={data.period}
                showShortcuts={showShortcuts}
              />

              <div ref={actionSectionRef} className="space-y-5 scroll-mt-4">
                <div>
                  <h3 className="text-sm font-semibold text-fg mb-2 flex items-center gap-2">
                    <i className="bx bx-task text-primary" aria-hidden />
                    액션 제안
                    {suggestions.length > 0 && (
                      <span className="badge badge-neutral">{suggestions.length}</span>
                    )}
                  </h3>
                  <ActionSuggestions items={suggestions} />
                </div>

                <div className="space-y-2">
                  {editable && year && month && (
                    <div className="flex items-center justify-end gap-2">
                      {reusedExisting && (
                        <span className="text-xs text-fg-subtle">
                          실적이 그대로라 기존 코멘트를 유지했습니다.
                        </span>
                      )}
                      <Button
                        tone="amber"
                        size="sm"
                        onClick={() => comment.mutate(false)}
                        isLoading={comment.isPending}
                      >
                        {!comment.isPending && <i className="bx bx-comment-detail text-sm" />}
                        코멘트 업데이트
                      </Button>
                      {/* 재사용했을 때만 보여준다 — 평소에는 선택지를 늘리지 않는다 */}
                      {reusedExisting && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => comment.mutate(true)}
                          isLoading={comment.isPending}
                        >
                          {!comment.isPending && <i className="bx bx-refresh text-sm" />}
                          새로 생성
                        </Button>
                      )}
                    </div>
                  )}
                  {comment.error && <Alert>{comment.error.message}</Alert>}
                  <CommentSection text={data.comment ?? ''} updatedAt={data.comment_updated_at} />
                </div>
              </div>

              <div className="grid gap-4 xl:grid-cols-2">
                <TrendChart points={totalTrend} title="일별 추이" bands={usualBands} />
                <MediaShareBars rows={data.by_media} />
              </div>

              {(data.compare_mom || data.compare_yoy) && (
                <div>
                  <h3 className="text-sm font-medium text-fg-muted mb-2">기간 비교</h3>
                  <PeriodCompareTable
                    current={data.total}
                    currentLabel={data.period}
                    mom={data.compare_mom}
                    yoy={data.compare_yoy}
                  />
                </div>
              )}

              <div>
                <h3 className="text-sm font-medium text-fg-muted mb-2">매체별 현황</h3>
                <SummaryTable rows={data.by_media} />
              </div>
            </>
          ) : (
            <MediaTabPanel
              campaignType={activeTab}
              data={data}
              editable={editable}
              pendingRows={pendingRows}
              onRequestEdit={(row) => openEdit(activeTab, row)}
              onRequestAdd={() => openAdd(activeTab)}
            />
          )}
        </div>
      </div>
    </>
  );
}

// ── 매체별 일별 탭 ────────────────────────────────────────────────────────────

interface MediaTabPanelProps {
  campaignType: string;
  data: ReportData;
  editable: boolean;
  pendingRows: ReturnType<typeof usePendingRows>;
  onRequestEdit: (row: MediaDailyRow) => void;
  onRequestAdd: () => void;
}

function MediaTabPanel({
  campaignType,
  data,
  editable,
  pendingRows,
  onRequestEdit,
  onRequestAdd,
}: MediaTabPanelProps) {
  const tabDiff = data.diff?.[campaignType];
  const addedCount = tabDiff?.added.length ?? 0;
  const updatedCount = tabDiff?.updated.length ?? 0;

  const rows = pendingRows.mergedRows(campaignType);
  // 표가 실제로 그리는 행 수와 같은 기준을 쓴다 — 어긋나면 표에는 31일이 보이는데
  // 머리말은 "0일" 이라고 말하게 된다
  const visibleCount = rows.filter((r) => r.pendingStatus !== undefined || hasAnyMetric(r)).length;

  // 삭제 예정 행은 뺀다 — 표에서는 취소선으로 남지만 그래프에서는 이미 없는 값이다.
  // (mergedRows 가 매 렌더 새 배열을 만들어서 useMemo 를 걸어도 어차피 다시 돈다)
  const trendPoints = toTrendPoints(rows.filter((r) => r.pendingStatus !== 'deleted'));

  return (
    <div>
      <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <h3 className="text-sm font-medium text-fg-muted">{mediaLabel(campaignType)} 일별 데이터</h3>
          {addedCount > 0 && (
            <span className="badge badge-success">
              <i className="bx bx-plus text-[10px]" />신규 {addedCount}일
            </span>
          )}
          {updatedCount > 0 && (
            <span className="badge badge-warn">
              <i className="bx bx-refresh text-[10px]" />교체 {updatedCount}일
            </span>
          )}
          {visibleCount > 0 && (
            <span className="text-xs text-fg-subtle">{visibleCount}일 데이터</span>
          )}
          {editable && visibleCount > 0 && (
            <span className="text-xs text-fg-subtle">· 행 클릭 시 상세 보기</span>
          )}
        </div>

        {editable && (
          <Button variant="outline" size="sm" onClick={onRequestAdd}>
            <i className="bx bx-plus text-sm" />
            행 추가
          </Button>
        )}
      </div>

      <div className="mb-4">
        <TrendChart points={trendPoints} title="일별 추이" />
      </div>

      <DailyTable
        rows={rows}
        diff={tabDiff}
        mediaLabel={campaignType}
        editable={editable}
        onEdit={onRequestEdit}
        onDelete={(date) => pendingRows.stageDelete(campaignType, date)}
        onRestoreDelete={(date) => pendingRows.unstage(campaignType, date)}
      />
    </div>
  );
}
