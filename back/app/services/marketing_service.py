import pandas as pd
from app.repositories.marketing_repo import MarketingRepository
from app.services.marketing_csv import (
    _GOOGLE_CONV_COUNT_COLUMNS,
    _GOOGLE_CONV_VALUE_COLUMNS,
    FileEntry,
    _is_conversion,
    _is_google_campaign,
    _is_kakao,
    _is_single_media_daily,
    _pick_column,
    _read_csv,
    _to_date,
    _to_number,
    period_from_file,
)

# 네이버 캠페인유형 → 매체 라벨
NAVER_CAMPAIGN_MAP: dict[str, str] = {
    "파워링크": "네이버SA",
    "브랜드검색/신제품검색": "네이버BS",
    "파워컨텐츠": "네이버PSA",
    "검색": "구글SA",
}


def _google_conv_subset(df_conv: pd.DataFrame | None) -> pd.DataFrame | None:
    """네이버·구글 전환 파일이 섞여 concat된 df_conv에서 구글(전환 액션 컬럼) 행만 추림"""
    if df_conv is None or df_conv.empty or "전환 액션" not in df_conv.columns:
        return None
    g = df_conv[df_conv["전환 액션"].notna()].copy()
    return g if not g.empty else None


def _naver_conv_subset(df_conv: pd.DataFrame | None) -> pd.DataFrame | None:
    """섞여 concat된 df_conv에서 네이버(전환 유형 컬럼) 행만 추림"""
    if df_conv is None or df_conv.empty or "전환 유형" not in df_conv.columns:
        return None
    n = df_conv[df_conv["전환 유형"].notna()].copy()
    return n if not n.empty else None


# 구글 전환 액션 → 표시 카테고리 통합 규칙 (의뢰자 요청):
#   설명회신청 = 설명회신청 + 설명회신청완료_MO
#   구매완료   = 인강구매완료 + 인강구매완료_의약
#   회원가입   = 회원가입 (그대로)
GOOGLE_CONV_ACTION_MAP: dict[str, str] = {
    "설명회신청": "apply",
    "설명회신청완료_MO": "apply",
    "인강구매완료": "purchase",
    "인강구매완료_의약": "purchase",
    "회원가입": "signup",
}

_GOOGLE_CONV_CATEGORIES = ("purchase", "signup", "apply")


def _google_conv_normalized(df_conv: pd.DataFrame) -> pd.DataFrame:
    """구글 전환 df → date / category / conv / value 4컬럼으로 정규화.

    GOOGLE_CONV_ACTION_MAP 에 없는 전환 액션은 버린다. 가치 컬럼은 전환수만 골라
    내보낸 파일에는 아예 없을 수 있는데, 그때는 0으로 둔다 — 매출이 비는 것과
    업로드 자체가 실패하는 것은 전혀 다른 문제라서 여기서 멈추지 않는다.
    """
    count_col = _pick_column(df_conv, _GOOGLE_CONV_COUNT_COLUMNS)
    if count_col is None:
        return pd.DataFrame(columns=["date", "category", "conv", "value"])

    c = df_conv.copy()
    c["category"] = c["전환 액션"].map(GOOGLE_CONV_ACTION_MAP)
    c = c[c["category"].notna()].copy()
    if c.empty:
        return pd.DataFrame(columns=["date", "category", "conv", "value"])

    c["date"] = c["일"].apply(_to_date)
    c["conv"] = _to_number(c[count_col])
    value_col = _pick_column(df_conv, _GOOGLE_CONV_VALUE_COLUMNS)
    c["value"] = _to_number(c[value_col]) if value_col else 0.0
    return c[["date", "category", "conv", "value"]]


def _google_conv_daily(c: pd.DataFrame) -> pd.DataFrame:
    """정규화된 구글 전환 → 날짜별 purchase/signup/apply/revenue.

    매출은 구매 전환의 '전환 가치'만 합한다 (회원가입·신청은 금액이 없거나 의미가 없다).
    """
    daily = (
        c.pivot_table(index="date", columns="category", values="conv", aggfunc="sum", fill_value=0)
        .reset_index()
    )
    revenue = (
        c[c["category"] == "purchase"]
        .groupby("date", as_index=False)["value"].sum()
        .rename(columns={"value": "revenue"})
    )
    return daily.merge(revenue, on="date", how="left")


def _fill_missing_conv_columns(daily: pd.DataFrame) -> pd.DataFrame:
    """그 기간에 한 건도 없던 전환 카테고리·매출 컬럼을 0으로 채운다."""
    for cat in (*_GOOGLE_CONV_CATEGORIES, "revenue"):
        if cat not in daily.columns:
            daily[cat] = 0.0
    return daily.fillna(0)


class MarketingService:
    def __init__(self, repo: MarketingRepository):
        self.repo = repo
        self.current_period = "26년 5월"

    def _extract_period(self, filename: str, content: bytes | None = None) -> None:
        period = period_from_file(filename, content)
        if period is not None:
            self.current_period = period

    # ------------------------------------------------------------------ #
    # KPI 계산                                                             #
    # ------------------------------------------------------------------ #
    def _calc_kakao_kpis(self, df: pd.DataFrame) -> dict[str, pd.DataFrame]:
        """카카오 맞춤보고서 → 카카오SA 일별 KPI"""
        df = df.copy()
        df["date"] = df["시작일"].apply(_to_date)
        for col in ("노출수", "클릭수", "비용"):
            df[col] = pd.to_numeric(df[col].astype(str).str.replace(",", ""), errors="coerce").fillna(0)
        daily = (
            df.groupby("date", as_index=False)
            .agg(impressions=("노출수", "sum"), clicks=("클릭수", "sum"), cost=("비용", "sum"))
        )
        for col in ("signup", "purchase", "revenue", "total_conv", "apply"):
            daily[col] = 0.0
        c_imp = daily["impressions"].replace(0, float("nan"))
        c_clk = daily["clicks"].replace(0, float("nan"))
        c_cst = daily["cost"].replace(0, float("nan"))
        daily["ctr"] = (daily["clicks"] / c_imp).fillna(0)
        daily["cpc"] = (daily["cost"] / c_clk).fillna(0)
        daily["conv_rate"] = 0.0
        daily["conv_cost"] = 0.0
        daily["roas"] = (daily["cost"] / c_cst).fillna(0)  # ROAS=0 since revenue=0
        daily = daily.fillna(0)
        return {"카카오SA": daily}

    def _calc_unknown_as_kakao(self, df_media: pd.DataFrame) -> dict[str, pd.DataFrame]:
        """NAVER_CAMPAIGN_MAP에 없는 캠페인유형 rows → 카카오SA로 집계"""
        known = set(NAVER_CAMPAIGN_MAP.keys())
        leftover = df_media[~df_media["캠페인유형"].isin(known)].copy()
        if leftover.empty:
            return {}
        leftover["date"] = leftover["일별"].apply(_to_date)
        cost_col = next((c for c in ("총비용", "비용") if c in leftover.columns), None)
        for col in ("노출수", "클릭수"):
            leftover[col] = pd.to_numeric(leftover[col].astype(str).str.replace(",", ""), errors="coerce").fillna(0)
        if cost_col:
            leftover[cost_col] = pd.to_numeric(leftover[cost_col].astype(str).str.replace(",", ""), errors="coerce").fillna(0)
        agg: dict = {"impressions": ("노출수", "sum"), "clicks": ("클릭수", "sum")}
        if cost_col:
            agg["cost"] = (cost_col, "sum")
        daily = leftover.groupby("date", as_index=False).agg(**agg).fillna(0)
        if "cost" not in daily.columns:
            daily["cost"] = 0.0
        for col in ("signup", "purchase", "revenue", "total_conv", "apply"):
            daily[col] = 0.0
        c_imp = daily["impressions"].replace(0, float("nan"))
        c_clk = daily["clicks"].replace(0, float("nan"))
        daily["ctr"] = (daily["clicks"] / c_imp).fillna(0)
        daily["cpc"] = (daily["cost"] / c_clk).fillna(0)
        daily["conv_rate"] = 0.0
        daily["conv_cost"] = 0.0
        daily["roas"] = 0.0
        return {"카카오SA": daily.fillna(0)}

    def _compute_kpi_ratios(self, daily: pd.DataFrame) -> pd.DataFrame:
        """purchase/signup/apply/revenue/impressions/clicks/cost가 채워진 daily df에
        CTR/CPC/전환율 등 파생 지표를 계산한다. 매체별 KPI 계산 공용 마무리 단계."""
        daily["total_conv"] = daily["purchase"] + daily["signup"] + daily["apply"]
        daily["total_conv_ex"] = daily["purchase"] + daily["signup"]

        c_imp = daily["impressions"].replace(0, float("nan"))
        c_clk = daily["clicks"].replace(0, float("nan"))
        c_cost = daily["cost"].replace(0, float("nan"))
        c_tc = daily["total_conv"].replace(0, float("nan"))
        c_tc_ex = daily["total_conv_ex"].replace(0, float("nan"))
        c_pur = daily["purchase"].replace(0, float("nan"))

        daily["ctr"] = (daily["clicks"] / c_imp).fillna(0)
        daily["cpc"] = (daily["cost"] / c_clk).fillna(0)
        daily["conv_rate"] = (daily["total_conv"] / c_clk).fillna(0)
        daily["conv_cost"] = (daily["cost"] / c_tc).fillna(0)
        daily["conv_rate_ex"] = (daily["total_conv_ex"] / c_clk).fillna(0)
        daily["conv_cost_ex"] = (daily["cost"] / c_tc_ex).fillna(0)
        daily["signup_rate"] = (daily["signup"] / c_clk).fillna(0)
        daily["purchase_rate"] = (daily["purchase"] / c_clk).fillna(0)
        daily["roas"] = (daily["revenue"] / c_cost).fillna(0)
        daily["revenue_per_purchase"] = (daily["revenue"] / c_pur).fillna(0)
        daily["apply_rate"] = (daily["apply"] / c_clk).fillna(0)
        return daily.fillna(0)

    def _finalize_daily_kpis(
        self,
        daily: pd.DataFrame,
        df_conv: pd.DataFrame | None,
        campaign_type: str,
    ) -> pd.DataFrame:
        """impressions/clicks/cost가 이미 일자별로 집계된 daily df에 네이버 전환 데이터를
        조인하고 파생 지표를 계산한다. _calc_kpis / _calc_single_media_kpis 공용."""
        # 전환 데이터 피벗 조인.
        # '캠페인유형' 이 있는지 확인하는 이유: 여기 오는 건 네이버 전환 데이터여야 하는데,
        # 구글 전환 파일만 섞여 올라오면 그 컬럼이 없어 KeyError 로 업로드가 통째로 죽는다.
        if df_conv is not None and not df_conv.empty and "캠페인유형" in df_conv.columns:
            c = df_conv[df_conv["캠페인유형"] == campaign_type].copy()
            if not c.empty:
                c["date"] = c["일별"].apply(_to_date)
                pivot = (
                    c.pivot_table(
                        index="date",
                        columns="전환 유형",
                        values=["총 전환수", "총 전환매출액(원)"],
                        aggfunc="sum",
                        fill_value=0,
                    )
                    .reset_index()
                )
                pivot.columns = [
                    "_".join(filter(None, map(str, col))).strip()
                    for col in pivot.columns
                ]
                daily = daily.merge(pivot, on="date", how="left").fillna(0)

        def _col(prefix: str, name: str) -> pd.Series:
            key = f"{prefix}_{name}"
            return daily[key] if key in daily.columns else pd.Series(0, index=daily.index, dtype=float)

        daily["purchase"] = _col("총 전환수", "구매완료")
        daily["signup"] = _col("총 전환수", "회원가입")
        daily["apply"] = _col("총 전환수", "신청 완료")
        daily["revenue"] = _col("총 전환매출액(원)", "구매완료")
        return self._compute_kpi_ratios(daily)

    def _calc_google_kpis(
        self,
        df_campaign: pd.DataFrame,
        df_conv: pd.DataFrame | None,
    ) -> dict[str, pd.DataFrame]:
        """구글 Ads 데이터 관리자 내보내기(캠페인 + 전환) → 구글SA 일별 KPI.
        전환 액션 통합 규칙은 GOOGLE_CONV_ACTION_MAP 참고 (의뢰자 요청 사항)."""
        m = df_campaign.copy()
        m["date"] = m["일"].apply(_to_date)
        cost_col = next(c for c in m.columns if "비용" in c)
        for col in ("노출수", "클릭수", cost_col):
            m[col] = _to_number(m[col])
        daily = (
            m.groupby("date", as_index=False)
            .agg(impressions=("노출수", "sum"), clicks=("클릭수", "sum"), cost=(cost_col, "sum"))
        )

        if df_conv is not None and not df_conv.empty:
            c = _google_conv_normalized(df_conv)
            if not c.empty:
                # outer 조인 — 캠페인 파일에 없는 날짜에 전환이 잡혀 있어도 버리지 않는다.
                # (두 파일의 기간이 하루라도 어긋나면 그날 전환이 통째로 사라졌었다)
                daily = daily.merge(_google_conv_daily(c), on="date", how="outer")

        daily = _fill_missing_conv_columns(daily)
        return {"구글SA": self._compute_kpi_ratios(daily)}

    def _calc_google_conv_only_kpis(self, df_conv: pd.DataFrame) -> dict[str, pd.DataFrame]:
        """구글 전환 데이터만 업로드된 경우 (노출·클릭·비용 = 0)"""
        c = _google_conv_normalized(df_conv)
        if c.empty:
            return {}

        daily = _fill_missing_conv_columns(_google_conv_daily(c))
        daily["impressions"] = 0.0
        daily["clicks"] = 0.0
        daily["cost"] = 0.0
        return {"구글SA": self._compute_kpi_ratios(daily)}

    def _calc_kpis(
        self,
        df_media: pd.DataFrame,
        df_conv: pd.DataFrame | None,
    ) -> dict[str, pd.DataFrame]:
        """매체 유형별 일별 KPI DataFrame 반환"""
        results: dict[str, pd.DataFrame] = {}

        for campaign_type, media_label in NAVER_CAMPAIGN_MAP.items():
            m = df_media[df_media["캠페인유형"] == campaign_type].copy()
            if m.empty:
                continue

            m["date"] = m["일별"].apply(_to_date)
            daily = (
                m.groupby("date", as_index=False)
                .agg(impressions=("노출수", "sum"), clicks=("클릭수", "sum"), cost=("총비용", "sum"))
            )
            results[media_label] = self._finalize_daily_kpis(daily, df_conv, campaign_type)

        return results

    def _calc_single_media_kpis(
        self,
        df_media: pd.DataFrame,
        df_conv: pd.DataFrame | None,
    ) -> dict[str, pd.DataFrame]:
        """캠페인유형 구분 없이 한 매체만 걸러서 내려받은 '일별' 리포트 처리.
        지금까지는 파워컨텐츠(네이버PSA) 단독 다운로드에서만 이 형식이 확인됨 —
        다른 매체도 동일 형식으로 내려받게 되면 파일 내용만으로는 구분이 불가능하므로
        그때는 업로드 시 매체를 직접 지정하는 UI가 필요하다."""
        m = df_media.copy()
        m["date"] = m["일별"].apply(_to_date)
        daily = (
            m.groupby("date", as_index=False)
            .agg(impressions=("노출수", "sum"), clicks=("클릭수", "sum"), cost=("총비용", "sum"))
        )
        return {"네이버PSA": self._finalize_daily_kpis(daily, df_conv, "파워컨텐츠")}

    # ------------------------------------------------------------------ #
    # 내부 유틸                                                            #
    # ------------------------------------------------------------------ #
    def _classify(self, files: list[FileEntry]) -> tuple[list[FileEntry], list[FileEntry]]:
        """파일 목록을 전환/매체로 자동 분류"""
        conv, media = [], []
        for content, filename in files:
            df = _read_csv(content)
            if _is_conversion(df):
                conv.append((content, filename))
            else:
                media.append((content, filename))
        return conv, media

    def _calc_conv_only_kpis(self, df_conv: pd.DataFrame) -> dict[str, pd.DataFrame]:
        """전환 데이터만 있을 때 (date, campaign_type) 기준으로 집계 (노출·클릭·비용 = 0)"""
        results: dict[str, pd.DataFrame] = {}
        df = df_conv.copy()
        df["date"] = df["일별"].apply(_to_date)

        for campaign_type, media_label in NAVER_CAMPAIGN_MAP.items():
            c = df[df["캠페인유형"] == campaign_type].copy()
            if c.empty:
                continue
            pivot = (
                c.pivot_table(
                    index="date",
                    columns="전환 유형",
                    values=["총 전환수", "총 전환매출액(원)"],
                    aggfunc="sum",
                    fill_value=0,
                )
                .reset_index()
            )
            pivot.columns = [
                "_".join(filter(None, map(str, col))).strip() for col in pivot.columns
            ]

            def _col(prefix: str, name: str) -> pd.Series:
                key = f"{prefix}_{name}"
                return pivot[key] if key in pivot.columns else pd.Series(0, index=pivot.index, dtype=float)

            pivot["purchase"] = _col("총 전환수", "구매완료")
            pivot["signup"] = _col("총 전환수", "회원가입")
            pivot["apply"] = _col("총 전환수", "신청 완료")
            pivot["revenue"] = _col("총 전환매출액(원)", "구매완료")
            pivot["impressions"] = 0.0
            pivot["clicks"] = 0.0
            pivot["cost"] = 0.0
            # 매체 파일이 같이 올라온 경로와 같은 컬럼 구성을 갖도록 파생 지표까지 계산한다
            results[media_label] = self._compute_kpi_ratios(pivot.fillna(0))
        return results

    # ------------------------------------------------------------------ #
    # 공개 메서드                                                           #
    # ------------------------------------------------------------------ #
    def process_and_analyze(
        self,
        conv_files: list[FileEntry],
        media_files: list[FileEntry],
    ) -> dict:
        """CSV 파싱 → DB 저장 + KPI 계산.

        동기 함수다. 예전에는 `async def` 였지만 본문에 await 가 하나도 없었고,
        실제로는 pandas 파싱·집계(CPU)와 DB 쓰기(블로킹 I/O)만 했다. 그 상태로
        이벤트 루프에서 실행되면 수십 MB CSV 를 처리하는 내내 서버 전체가 멈춘다.
        호출부는 BackgroundTasks 나 run_in_threadpool 로 스레드풀에서 돌린다.
        """
        media_kpis, media_authority, conv_authority = self._build_kpis(conv_files, media_files)
        rows_saved, diff, undo_id = self.repo.save_from_kpis(media_kpis, media_authority, conv_authority)

        return {
            "processed_rows": rows_saved,
            "ai_comment": "분석 완료",
            "media_kpis": media_kpis,
            "period": self.current_period,
            "diff": diff,
            "undo_id": undo_id,
        }

    def process_for_export(
        self,
        conv_files: list[FileEntry],
        media_files: list[FileEntry],
    ) -> tuple[dict[str, pd.DataFrame], str]:
        """DB 저장 없이 KPI 계산만 수행 → Excel 내보내기용.

        process_and_analyze 와 같은 이유로 동기 함수다. 계산은 _build_kpis 를 함께 쓴다
        — 예전엔 두 벌이라, 전환 CSV만 올리고 '저장 없이 엑셀만 받기'를 누르면 한쪽만
        빈 리포트가 나온 적이 있다.
        """
        media_kpis, _, _ = self._build_kpis(conv_files, media_files)
        return media_kpis, self.current_period

    def _build_kpis(
        self,
        conv_files: list[FileEntry],
        media_files: list[FileEntry],
    ) -> tuple[dict[str, pd.DataFrame], dict[str, bool], dict[str, bool]]:
        """CSV 를 읽어 매체 라벨별 일별 KPI 를 만든다 (저장하지 않음).

        반환: (media_kpis, media_authority, conv_authority). authority 는 이번 업로드에서
        각 라벨이 노출·클릭·비용(media) 또는 전환(conv) 데이터를 실제로 받았는지다 —
        파일을 하나씩 나눠 올릴 때 DB에 이미 저장된 값이 이번에 빠진 쪽(예: 전환만
        올리면서 media=0)으로 덮어써지는 걸 막는 데 쓴다.
        기간(self.current_period)은 매체 파일마다, 매체 파일이 없으면 첫 전환 파일에서 읽는다.
        """
        conv_dfs = [_read_csv(c) for c, _ in conv_files]
        df_conv = (
            pd.concat(conv_dfs, ignore_index=True).drop_duplicates()
            if conv_dfs
            else pd.DataFrame()
        )
        # 매체별로 전환 파일 형식이 달라 미리 갈라 둔다 — 한쪽 형식만 올라왔을 때
        # 반대쪽 처리 코드가 없는 컬럼을 찾다 죽지 않도록.
        google_conv = _google_conv_subset(df_conv if not df_conv.empty else None)
        naver_conv = _naver_conv_subset(df_conv if not df_conv.empty else None)

        media_kpis: dict[str, pd.DataFrame] = {}
        media_authority: dict[str, bool] = {}
        conv_authority: dict[str, bool] = {}

        def _merge(new_kpis: dict, has_media: bool, has_conv: bool) -> None:
            for label, kpi_df in new_kpis.items():
                if label in media_kpis:
                    media_kpis[label] = (
                        pd.concat([media_kpis[label], kpi_df], ignore_index=True)
                        .groupby("date", as_index=False)
                        .sum()
                    )
                else:
                    media_kpis[label] = kpi_df
                media_authority[label] = media_authority.get(label, False) or has_media
                conv_authority[label] = conv_authority.get(label, False) or has_conv

        for content, filename in media_files:
            self._extract_period(filename, content)
            df_media = _read_csv(content)
            if _is_kakao(df_media):
                _merge(self._calc_kakao_kpis(df_media), has_media=True, has_conv=False)
            elif _is_single_media_daily(df_media):
                _merge(
                    self._calc_single_media_kpis(df_media, naver_conv),
                    has_media=True, has_conv=naver_conv is not None,
                )
            elif _is_google_campaign(df_media):
                _merge(
                    self._calc_google_kpis(df_media, google_conv),
                    has_media=True, has_conv=google_conv is not None,
                )
            else:
                _merge(
                    self._calc_kpis(df_media, naver_conv),
                    has_media=True, has_conv=naver_conv is not None,
                )
                # 알 수 없는 캠페인유형 → 카카오SA 폴백
                _merge(self._calc_unknown_as_kakao(df_media), has_media=True, has_conv=False)

        # 어떤 매체 파일도 다루지 않은 전환 데이터를 노출·클릭·비용 없이 따로 반영한다.
        # 두 경우에 걸린다:
        #   1) 전환 파일만 올린 경우 (매체 파일이 아예 없음)
        #   2) 구글 전환 + 네이버 매체처럼 섞어 올려 구글 캠페인 파일이 빠진 경우
        #      — 예전에는 media_kpis 가 비어 있을 때만 이 블록을 타서, 2번에서 구글
        #        전환이 에러 없이 통째로 사라졌다.
        # 저장할 때는 has_media=False 로 표시해 DB에 이미 있는 노출·클릭·비용을 지키게 한다.
        if not df_conv.empty:
            if not media_files:
                content, filename = conv_files[0]
                self._extract_period(filename, content)

            def _merge_conv_only(new_kpis: dict) -> None:
                for label, kpi_df in new_kpis.items():
                    if media_authority.get(label):
                        continue  # 매체 파일이 이 라벨의 전환까지 이미 조인했다
                    _merge({label: kpi_df}, has_media=False, has_conv=True)

            if google_conv is not None:
                _merge_conv_only(self._calc_google_conv_only_kpis(google_conv))
            if naver_conv is not None:
                _merge_conv_only(self._calc_conv_only_kpis(naver_conv))

        return media_kpis, media_authority, conv_authority
