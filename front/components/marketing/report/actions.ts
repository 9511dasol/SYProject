import type {
  Decomposition,
  DecompositionFactor,
  MediaSummary,
  MetricUsualRange,
  ReportData,
  UsualRangeMetric,
} from '@/types/marketing';
import { TARGET_NAMES, amountText, factorContribution } from './decomposition';
import { mediaLabel } from '@/lib/marketingMeta';

/**
 * 지표 상태에 따른 권장 액션 룰 엔진.
 *
 * AI 코멘트와 달리 결정적(deterministic)이다 — 같은 수치면 항상 같은 제안이 나오고,
 * 토큰 비용 없이 리포트를 열 때마다 즉시 계산된다. "왜 이 제안이 나왔는지"를
 * evidence 로 함께 보여줘서 담당자가 근거를 바로 검증할 수 있게 한다.
 *
 * 임계값은 전부 아래 상수로 모아 둔다 — 운영하며 감도가 안 맞으면 여기만 조정한다.
 */

/** ROAS 손익분기 — 이 밑이면 광고비가 매출보다 크다 (비율값, 1.0 = 100%) */
const ROAS_BREAK_EVEN = 1.0;
/** ROAS가 전월 대비 이만큼(%p 기준 비율값) 떨어지면 경고 */
const ROAS_DROP_PP = 0.2;
/** CTR이 전월 대비 이만큼(%p 기준 비율값) 떨어지면 소재 피로 의심 */
const CTR_DROP_PP = 0.005;
/** CPC가 전월 대비 이 배율 이상이면 입찰 경쟁 심화 의심 */
const CPC_SPIKE_RATIO = 1.15;
/** 전환율이 전월 대비 이 비율 이상 상대 하락하면 전환 경로 점검 */
const CONV_RATE_DROP_RATIO = 0.15;
/** 매체 CTR이 계정 평균의 이 배율 미만이면 소재 점검 대상 */
const MEDIA_CTR_VS_AVG = 0.5;
/** 매체별 룰이 의미를 가지려면 최소 이만큼의 노출·클릭은 있어야 한다 */
const MEDIA_MIN_IMPRESSIONS = 1000;
const MEDIA_MIN_CLICKS = 30;

/** warn 점검 필요 · info 참고(임계값은 넘었지만 이 계정의 평소 범위 안) · good 긍정 신호 */
export type ActionSeverity = 'warn' | 'info' | 'good';

export interface ActionSuggestion {
  severity: ActionSeverity;
  /** 어느 지표에서 나온 제안인지 — 화면 배지 */
  metric: string;
  title: string;
  /** 제안의 근거 수치 — "CTR 4.2% (전월 5.1%, -0.9%p)" 꼴 */
  evidence: string;
  actions: string[];
  /**
   * 이 제안을 "참고"로 낮출 수 있는 평소 범위 지표(기능 B) — 전부 평소 범위 안이면 낮춘다.
   * 비우면 낮추지 않는다: ROAS 100% 미만(손익 문제는 평소여도 본다), 매체별 룰(평소 범위는
   * 계정 전체만).
   */
  usualMetrics?: UsualRangeMetric[];
}

const USUAL_NAMES: Record<UsualRangeMetric, string> = {
  cost: '광고비',
  clicks: '클릭',
  revenue: '매출',
  cvr: '전환율',
  roas: 'ROAS',
};

/**
 * 고정 임계값은 넘었지만 관련 지표가 모두 이 계정의 평소 범위 안이면 "점검 필요" → "참고".
 *
 * 같은 "CPC +15%"라도 늘 그 정도로 출렁이는 계정이면 손볼 일이 아니다. 평소 범위는
 * 7일 평균이 사흘 이어서 평소를 벗어났는지로 판정한다(insight/baseline.py) — 한 달
 * 안에 그런 사건이 없으면 "안"이다. 기록 부족이면 판단할 근거가 없으니 그대로 둔다.
 * 평소 범위가 없으면(기능 B 플래그 꺼짐) 아무것도 바꾸지 않는다.
 */
function downgradeUsual(item: ActionSuggestion, ranges: MetricUsualRange[] | undefined): ActionSuggestion {
  const metrics = item.usualMetrics ?? [];
  if (item.severity !== 'warn' || metrics.length === 0 || !ranges?.length) return item;
  const allIn = metrics.every((m) => ranges.find((r) => r.metric === m)?.status === 'in');
  if (!allIn) return item;
  const names = metrics.map((m) => USUAL_NAMES[m]).join('·');
  return {
    ...item,
    severity: 'info',
    evidence: `${item.evidence} · ${names} ${metrics.length > 1 ? '모두 ' : ''}평소 범위 안 — 이 계정에서 흔한 폭의 변동이라 참고로 낮췄습니다`,
  };
}

const pct = (v: number, digits = 1) => `${(v * 100).toFixed(digits)}%`;
const pp = (v: number) => `${v > 0 ? '+' : ''}${(v * 100).toFixed(1)}%p`;
const won = (v: number) => `${Math.round(v).toLocaleString('ko-KR')}원`;

/**
 * 근거 문구 뒤에 붙일 기여액 — "· 매출 영향 -137,401원 (클릭률 요인)".
 *
 * 같은 하락이라도 매출에 준 영향은 매체 규모에 따라 천차만별이라, 비율만 보고는 어느
 * 제안부터 볼지 정할 수 없다. 금액은 요약 탭 "매출이 왜 변했나" 카드와 같은 분해 결과다.
 *
 * 그 요인이 매출을 **끌어내린** 달에만 붙인다. 경고는 "문제가 있다"는 말인데, 기여액은
 * 전월 대비 "변화"라 같은 요인이 오히려 매출을 올린 달도 있다 — CPC 가 올랐어도 노출 단가는
 * 나아졌거나, CTR 이 계정 평균의 절반 이하여도 전월보다는 좋아진 경우다. 그때 "매출 영향
 * +1,692만 원"을 경고 옆에 두면 경고와 반대로 읽힌다(2026-12-18 개발 DB 6월 화면).
 * 분해가 없거나(전월 데이터 없음), 그 요인 칸이 없거나, 끌어내리지 않았으면 빈 문자열.
 */
function impact(
  d: Decomposition | null | undefined,
  factor: DecompositionFactor,
  factorLabel: string,
  media?: string,
): string {
  if (!d) return '';
  const amount = factorContribution(d, factor, media);
  if (amount === null) return '';
  // 반올림 뒤 "0원"·"+…" 이면 붙이지 않는다 — 화면에 보이는 값으로 판단한다
  const text = amountText(amount, d.target);
  if (!text.startsWith('-')) return '';
  return ` · ${TARGET_NAMES[d.target]} 영향 ${text} (${factorLabel} 요인)`;
}

function convRate(s: MediaSummary): number {
  return s.clicks > 0 ? s.total_conv / s.clicks : 0;
}

/**
 * CPC 를 움직이는 두 요인(노출 단가·클릭률) 가운데 매출을 끌어내린 것들 — 많이 끌어내린 순.
 *
 * CPC = 광고비 ÷ 클릭 = (광고비 ÷ 노출) ÷ (클릭 ÷ 노출) 이라 CPC 가 오른 까닭은 노출 단가가
 * 올랐거나 클릭률이 떨어졌거나 둘 중 하나다. 원인은 **매체별 분해**(요약 탭 "매출이 왜 변했나"와
 * 같은 값)로 고른다 — 계정 합계로 나누면 싼 디스플레이 노출과 비싼 검색 노출의 비중 변화가 섞여,
 * 매체 안에서는 노출 단가가 올랐는데 합계로는 "노출 단가 -20%"처럼 반대로 나온다(2025-10 개발 DB).
 * 분해가 없거나 두 요인 모두 매출을 끌어내리지 않았으면 빈 배열.
 */
function cpcDrags(d: Decomposition | null | undefined): { factor: 'imp_per_cost' | 'ctr'; label: string; amount: number }[] {
  if (!d) return [];
  const factors = [
    { factor: 'imp_per_cost' as const, label: '노출 단가' },
    { factor: 'ctr' as const, label: '클릭률' },
  ];
  return factors
    .map((f) => ({ ...f, amount: factorContribution(d, f.factor) }))
    .filter((f): f is typeof f & { amount: number } => f.amount !== null && amountText(f.amount, d.target).startsWith('-'))
    .sort((a, b) => a.amount - b.amount);
}

/** 요약 탭 "액션 제안" — warn 먼저, 같은 심각도 안에서는 룰 정의 순서 */
export function buildActionSuggestions(data: ReportData): ActionSuggestion[] {
  const out: ActionSuggestion[] = [];
  const total = data.total;
  const mom = data.compare_mom?.total;
  const decomposition = data.compare_mom?.decomposition;
  const roasSplit = decomposition?.roas;

  // ── ROAS ──────────────────────────────────────────────────────────────────
  if (total.cost > 0 && total.roas < ROAS_BREAK_EVEN) {
    out.push({
      severity: 'warn',
      metric: 'ROAS',
      title: 'ROAS가 100% 미만 — 광고비가 매출보다 큽니다',
      evidence: `ROAS ${pct(total.roas)} (광고비 ${won(total.cost)} / 매출 ${won(total.revenue)})`,
      actions: ['키워드 입찰가 하향 검토', '저효율 키워드 제외', '효율 좋은 매체로 예산 재배분'],
    });
  } else if (mom && total.roas - mom.roas <= -ROAS_DROP_PP) {
    out.push({
      severity: 'warn',
      metric: 'ROAS',
      title: 'ROAS가 전월 대비 크게 하락했습니다',
      evidence:
        `ROAS ${pct(total.roas)} (전월 ${pct(mom.roas)}, ${pp(total.roas - mom.roas)})` +
        // 예산을 옮겨서인지, 매체 자체가 나빠져서인지 — 대응이 완전히 다르다
        (roasSplit ? ` · 매체 자체 효율 ${pp(roasSplit.rate)} · 예산 이동 ${pp(roasSplit.mix)}` : ''),
      actions: ['키워드 입찰가 확인', '매출 상위 키워드에 예산 집중', '전환 매출 집계 누락 여부 확인'],
      // ROAS 자체의 평소 범위(B9) — 광고비·매출 각각은 평소 안이어도 둘이 반대로 움직이면
      // ROAS 는 벗어날 수 있어, 두 지표보다 ROAS 하나를 보는 쪽이 정확하다
      usualMetrics: ['roas'],
    });
  }

  // ── CTR ───────────────────────────────────────────────────────────────────
  if (mom && total.ctr - mom.ctr <= -CTR_DROP_PP) {
    out.push({
      severity: 'warn',
      metric: 'CTR',
      title: 'CTR 하락 — 소재 피로도가 의심됩니다',
      evidence:
        `CTR ${pct(total.ctr)} (전월 ${pct(mom.ctr)}, ${pp(total.ctr - mom.ctr)})` +
        impact(decomposition, 'ctr', '클릭률'),
      actions: ['광고 소재 점검·교체', '신규 카피/이미지 A·B 테스트', '타겟·키워드와 소재 메시지 정합성 확인'],
      // 클릭 수가 평소대로면 CTR 하락은 노출이 늘어난 쪽이라 급히 손볼 일은 아니다
      usualMetrics: ['clicks'],
    });
  }

  // ── CPC ───────────────────────────────────────────────────────────────────
  // 원인은 매체별 분해에서 매출을 더 끌어내린 요인으로 고른다(cpcDrags). 클릭률이 원인인데 위 CTR
  // 카드가 이미 떴으면 별도 카드를 만들지 않고 그 카드에 CPC 상승을 덧붙인다 — 같은 원인·같은
  // 금액이 두 장의 "점검 필요"로 겹쳐 세지지 않게.
  if (mom && mom.cpc > 0 && total.cpc >= mom.cpc * CPC_SPIKE_RATIO) {
    const change = `CPC ${won(total.cpc)} (전월 ${won(mom.cpc)}, +${(((total.cpc - mom.cpc) / mom.cpc) * 100).toFixed(1)}%)`;
    const drags = cpcDrags(decomposition);
    const dragText = drags.length
      ? ` · ${TARGET_NAMES[decomposition!.target]} 영향 ` +
        drags.map((f) => `${f.label} 요인 ${amountText(f.amount, decomposition!.target)}`).join(' · ')
      : '';
    const ctrCard = out.find((x) => x.metric === 'CTR' && x.title.startsWith('CTR 하락'));
    if (drags[0]?.factor === 'ctr' && ctrCard) {
      ctrCard.metric = 'CTR·CPC';
      ctrCard.evidence += ` · 클릭률 하락으로 CPC도 올랐습니다: ${change.replace(/^CPC /, '')}`;
    } else if (drags[0]?.factor === 'ctr') {
      out.push({
        severity: 'warn',
        metric: 'CPC',
        title: 'CPC 급등 — 클릭률이 떨어져 클릭당 비용이 올랐습니다',
        evidence: change + dragText,
        actions: ['입찰가보다 광고 소재·문구를 먼저 점검', '타겟·키워드와 소재 메시지 정합성 확인', '클릭률 낮은 소재 교체'],
        usualMetrics: ['cost', 'clicks'],
      });
    } else {
      out.push({
        severity: 'warn',
        metric: 'CPC',
        // 분해로 노출 단가가 확인됐을 때만 단정한다 — 분해가 없으면 예전처럼 "의심"까지만
        title: drags.length
          ? 'CPC 급등 — 노출 단가가 올라 입찰 경쟁 심화가 의심됩니다'
          : 'CPC 급등 — 입찰 경쟁 심화가 의심됩니다',
        evidence: change + dragText,
        actions: ['키워드 입찰가 확인', '품질지수(광고 적합도) 점검', '고단가 키워드 노출 전략 재검토'],
        usualMetrics: ['cost', 'clicks'],
      });
    }
  }

  // ── 전환율 ────────────────────────────────────────────────────────────────
  const cr = convRate(total);
  const momCr = mom ? convRate(mom) : null;
  if (momCr !== null && momCr > 0 && (momCr - cr) / momCr >= CONV_RATE_DROP_RATIO) {
    out.push({
      severity: 'warn',
      metric: '전환율',
      title: '클릭은 유지되는데 전환율이 떨어졌습니다',
      evidence: `전환율 ${pct(cr, 2)} (전월 ${pct(momCr, 2)})` + impact(decomposition, 'cvr', '전환율'),
      actions: ['랜딩페이지·전환 경로 점검', '프로모션/가격 변경 여부 확인', '전환 스크립트 정상 동작 확인'],
      usualMetrics: ['cvr'],
    });
  }

  // ── 매체별 ────────────────────────────────────────────────────────────────
  for (const m of data.by_media) {
    if (m.impressions < MEDIA_MIN_IMPRESSIONS || m.clicks < MEDIA_MIN_CLICKS) continue;
    // m.label 은 DB 키('네이버PSA')다 — 화면에는 표시 이름('파워컨텐츠'), 기여액 조회에는 키
    const name = mediaLabel(m.label);

    if (m.cost > 0 && m.roas < ROAS_BREAK_EVEN && total.roas >= ROAS_BREAK_EVEN) {
      out.push({
        severity: 'warn',
        metric: 'ROAS',
        title: `${name} ROAS가 100% 미만입니다`,
        evidence: `${name} ROAS ${pct(m.roas)} (계정 전체 ${pct(total.roas)})`,
        actions: [`${name} 키워드 입찰가 확인`, `${name} 저효율 키워드 제외`, '효율 좋은 매체로 예산 이동 검토'],
      });
    }
    if (total.ctr > 0 && m.ctr < total.ctr * MEDIA_CTR_VS_AVG) {
      out.push({
        severity: 'warn',
        metric: 'CTR',
        title: `${name} CTR이 계정 평균의 절반 이하입니다`,
        evidence:
          `${name} CTR ${pct(m.ctr)} (계정 평균 ${pct(total.ctr)})` +
          impact(decomposition, 'ctr', '전월 대비 클릭률', m.label),
        actions: [`${name} 소재 점검·교체`, `${name} 타겟/키워드 매칭 재검토`],
      });
    }
  }

  // ── 긍정 신호 — 경고가 없을 때만이 아니라 함께 보여준다 (잘 되는 건 늘려야 하므로) ──
  if (mom && total.roas - mom.roas > 0 && total.ctr - mom.ctr > 0) {
    out.push({
      severity: 'good',
      metric: 'CTR·ROAS',
      title: '효율이 함께 개선되고 있습니다',
      evidence: `CTR ${pp(total.ctr - mom.ctr)} · ROAS ${pp(total.roas - mom.roas)} (전월 대비)`,
      actions: ['성과 상위 소재·키워드 예산 확대 고려', '잘 되는 소재의 변형(규격·카피) 추가 제작'],
    });
  }

  // 점검 필요 → 참고 → 긍정 신호 순. 같은 심각도 안에서는 룰 정의 순서(정렬이 안정적이다)
  const order: Record<ActionSeverity, number> = { warn: 0, info: 1, good: 2 };
  return out
    .map((item) => downgradeUsual(item, data.usual_range))
    .sort((a, b) => order[a.severity] - order[b.severity]);
}
