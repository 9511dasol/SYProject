import type { MediaSummary, MetricUsualRange, UsualRangeMetric } from '@/types/marketing';
import { DeltaChip, KpiCard } from './Badges';
import { COMPARE_METRICS, metricDelta } from './compare';

function convRateOf(s: MediaSummary): number {
  return s.clicks > 0 ? s.total_conv / s.clicks : 0;
}
import { fmt } from './shared';

/** 요약 탭 맨 위의 지표 카드 묶음 — 비교 기간(전월·전년동월)이 있으면 증감 칩이 붙는다 */
export default function KpiGrid({
  total,
  mom,
  yoy,
  usualRange,
}: {
  total: MediaSummary;
  /** 전월 합계 — 그 달 데이터가 없으면 undefined */
  mom?: MediaSummary;
  /** 전년동월 합계 — 그 달 데이터가 없으면 undefined */
  yoy?: MediaSummary;
  /** 계정 전체 광고비·클릭·매출·전환율·ROAS 의 평소 범위 판정 — 기능 B 플래그가 꺼져 있으면 빈 배열 */
  usualRange?: MetricUsualRange[];
}) {
  const usual = (metric: UsualRangeMetric) => usualRange?.find((r) => r.metric === metric);

  const convRate = convRateOf(total);

  // ROAS 손익분기 미달은 액션 제안(actions.ts)도 잡지만, 거기까지 스크롤하지 않는
  // 사람이 더 많다. 같은 임계값을 카드에서도 한 번 알린다.
  const roasWarning =
    total.cost > 0 && total.roas < 1 ? '광고비가 매출보다 큽니다' : undefined;

  const deltasOf = (key: (typeof COMPARE_METRICS)[number]['key']) => {
    if (!mom && !yoy) return undefined;
    const meta = COMPARE_METRICS.find((m) => m.key === key)!;
    return (
      <>
        {mom && <DeltaChip name="전월" delta={metricDelta(total[key], mom[key], meta.dir, meta.isRate)} />}
        {yoy && <DeltaChip name="전년" delta={metricDelta(total[key], yoy[key], meta.dir, meta.isRate)} />}
      </>
    );
  };

  return (
    <>
      {/* 열 수는 창 너비가 아니라 이 격자의 너비로 정한다(컨테이너 쿼리) — 사이드바가 펼쳐진 1024px 창에서
          격자가 714px 밖에 안 되는데 창 기준으로 6열이 되어 카드가 92px, 숫자("18,165,06")가 잘렸다.
          6열은 카드(134px)가 열 자리 숫자를 담을 수 있는 864px(54rem)부터 — 사이드바를 편 1280px 창(격자 870px)도 6열.
          240px(15rem) 밑(320px 휴대폰)은 2열이면 카드 안쪽이 62px 라 숫자가 안 들어가 1열 */}
      <div className="@container">
        <div className="grid grid-cols-1 @min-[15rem]:grid-cols-2 @lg:grid-cols-3 @min-[54rem]:grid-cols-6 gap-3">
          <KpiCard label="총 노출" value={fmt.num(total.impressions)} deltas={deltasOf('impressions')} />
          <KpiCard
            label="총 클릭"
            value={fmt.num(total.clicks)}
            deltas={deltasOf('clicks')}
            usual={usual('clicks')}
          />
          <KpiCard label="CTR" value={fmt.pct(total.ctr)} deltas={deltasOf('ctr')} />
          <KpiCard label="CPC" value={fmt.won(total.cpc)} deltas={deltasOf('cpc')} />
          <KpiCard
            label="총 광고비"
            value={fmt.won(total.cost)}
            deltas={deltasOf('cost')}
            usual={usual('cost')}
          />
          <KpiCard label="총 전환수" value={fmt.dec(total.total_conv)} deltas={deltasOf('total_conv')} />
        </div>
      </div>
      <div className="@container">
        <div className="grid grid-cols-1 @min-[15rem]:grid-cols-2 @lg:grid-cols-3 @min-[54rem]:grid-cols-5 gap-3">
          {/* 전환율은 기간 비교 표(COMPARE_METRICS)에 없는 지표라 증감 칩을 여기서 만든다 */}
          <KpiCard
            label="전환율"
            value={fmt.pct(convRate)}
            deltas={
              mom || yoy ? (
                <>
                  {mom && (
                    <DeltaChip name="전월" delta={metricDelta(convRate, convRateOf(mom), 'up-good', true)} />
                  )}
                  {yoy && (
                    <DeltaChip name="전년" delta={metricDelta(convRate, convRateOf(yoy), 'up-good', true)} />
                  )}
                </>
              ) : undefined
            }
            usual={usual('cvr')}
          />
          <KpiCard label="회원가입" value={fmt.dec(total.signup)} deltas={deltasOf('signup')} />
          <KpiCard label="구매완료" value={fmt.dec(total.purchase)} deltas={deltasOf('purchase')} />
          <KpiCard
            label="구매매출"
            value={fmt.won(total.revenue)}
            deltas={deltasOf('revenue')}
            usual={usual('revenue')}
          />
          <KpiCard
            label="ROAS"
            value={fmt.pct(total.roas)}
            deltas={deltasOf('roas')}
            warning={roasWarning}
            usual={usual('roas')}
          />
        </div>
      </div>
    </>
  );
}
