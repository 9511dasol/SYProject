import ScrollableTable from '@/components/ui/ScrollableTable';
import type { ComparePeriod, MediaSummary, SeasonalOut } from '@/types/marketing';
import { DeltaChip } from './Badges';
import { COMPARE_METRICS, metricDelta, type MetricMeta } from './compare';
import { NUM_CELL, STICKY_CELL, fmt } from './shared';

function cell(meta: MetricMeta, row: MediaSummary): string {
  return fmt[meta.format](row[meta.key]);
}

/** "+3.0%" — 계절 보정 열 */
function signedPct(ratio: number): string {
  return `${ratio >= 0 ? '+' : ''}${(ratio * 100).toFixed(1)}%`;
}

/**
 * 계절 보정 칸 (기능 B).
 *
 * 숫자 하나만 두면 판정처럼 읽힌다. 표본이 3개 미만이면 "참고"를 붙이고, 전체 문장
 * ("지난 2개 해의 같은 시기에는 …")은 마우스를 올리면 보인다.
 */
function SeasonalCell({ s }: { s?: SeasonalOut }) {
  if (!s) return <span className="text-fg-subtle">–</span>;
  const outside = s.in_usual_range === false;
  return (
    <span title={s.text} className="inline-flex items-center gap-1 justify-end">
      <span className={outside ? 'font-semibold text-badge-warn-fg' : 'text-fg'}>{signedPct(s.adjusted)}</span>
      {s.grade === 'reference' ? (
        <span className="text-[10px] text-fg-subtle">참고</span>
      ) : outside ? (
        <span className="text-[10px] text-badge-warn-fg">범위 밖</span>
      ) : null}
    </span>
  );
}

/**
 * 요약 탭의 기간 비교 표 — 전년동월·전월·당월을 지표별로 나란히 놓고 증감을 보여준다.
 * 비교 기간이 하나도 없으면(과거 데이터 미업로드) 호출부에서 아예 그리지 않는다.
 */
export default function PeriodCompareTable({
  current,
  currentLabel,
  mom,
  yoy,
}: {
  current: MediaSummary;
  currentLabel: string;
  mom?: ComparePeriod | null;
  yoy?: ComparePeriod | null;
}) {
  // 합산 지표(노출·클릭·광고비·전환수·매출)만 온다 — 비율 지표 줄은 "–"
  const seasonal = mom?.seasonal ?? [];
  const seasonalOf = (key: string) => seasonal.find((s) => s.metric === key);

  return (
    <>
      <ScrollableTable hint="옆으로 밀어서 나머지 기간을 볼 수 있어요">
        <table className="min-w-full text-sm">
          <thead>
            <tr>
              <th scope="col" className={`px-3 py-2 text-xs font-medium whitespace-nowrap text-left ${STICKY_CELL}`}>
                지표
              </th>
              {yoy && (
                <th scope="col" className="px-3 py-2 text-xs font-medium whitespace-nowrap text-right">
                  {yoy.label} <span className="text-fg-subtle font-normal">(전년동월)</span>
                </th>
              )}
              {mom && (
                <th scope="col" className="px-3 py-2 text-xs font-medium whitespace-nowrap text-right">
                  {mom.label} <span className="text-fg-subtle font-normal">(전월)</span>
                </th>
              )}
              <th scope="col" className="px-3 py-2 text-xs font-medium whitespace-nowrap text-right">
                {currentLabel} <span className="text-fg-subtle font-normal">(당월)</span>
              </th>
              {yoy && (
                <th scope="col" className="px-3 py-2 text-xs font-medium whitespace-nowrap text-right">
                  전년比
                </th>
              )}
              {mom && (
                <th scope="col" className="px-3 py-2 text-xs font-medium whitespace-nowrap text-right">
                  전월比
                </th>
              )}
              {seasonal.length > 0 && (
                <th scope="col" className="px-3 py-2 text-xs font-medium whitespace-nowrap text-right">
                  계절 보정
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {COMPARE_METRICS.map((meta, i) => (
              <tr key={meta.key} className={i % 2 === 0 ? 'tr-even' : 'tr-odd'}>
                <td className={`px-3 py-2 font-medium whitespace-nowrap ${STICKY_CELL}`}>{meta.label}</td>
                {yoy && <td className={NUM_CELL}>{cell(meta, yoy.total)}</td>}
                {mom && <td className={NUM_CELL}>{cell(meta, mom.total)}</td>}
                <td className={`${NUM_CELL} font-semibold`}>{cell(meta, current)}</td>
                {yoy && (
                  <td className={NUM_CELL}>
                    <DeltaChip
                      delta={metricDelta(current[meta.key], yoy.total[meta.key], meta.dir, meta.isRate)}
                    />
                  </td>
                )}
                {mom && (
                  <td className={NUM_CELL}>
                    <DeltaChip
                      delta={metricDelta(current[meta.key], mom.total[meta.key], meta.dir, meta.isRate)}
                    />
                  </td>
                )}
                {seasonal.length > 0 && (
                  <td className={NUM_CELL}>
                    <SeasonalCell s={seasonalOf(meta.key)} />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </ScrollableTable>
      {seasonal.length > 0 && (
        <p className="mt-1.5 text-[11px] text-fg-subtle">
          계절 보정 = 전월 대비 변화에서 과거 같은 시기의 전월 대비 변화(중앙값)만큼을 걷어 낸 값입니다.
          과거 표본이 3개 미만이면 <span className="text-fg-muted">참고</span>로만 보세요 — 해가
          쌓일수록 판정할 수 있습니다. 값에 마우스를 올리면 근거 문장이 보입니다.
        </p>
      )}
    </>
  );
}
