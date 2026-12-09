export type RetrievalStep = { query: string; step: string; status: string; seconds: number | null; reason?: string | null }

const labels: Record<string, string> = {
  recall_wall: '召回总等待', bm25: 'BM25 关键词召回', recall: '召回工具（含排队）',
  recall_queue: '召回工具排队', index_ready: '准备索引及映射', encode: 'DPR 查询编码', query_transfer: '查询向量传至 CPU',
  faiss: 'Faiss 搜索候选', vector_read: '读取并组装原始向量', vector_transfer: '候选向量传至 GPU',
  exact_score: '精确打分及取回分数', topk: '选取 Top 300', mapping: '映射商品 ID', full_scan: '向量全库扫描',
  catalog_scope: '交易目录字段过滤及召回', catalog_fallback: '采用目录候选顺序', shown_fallback: '采用已展示顺序',
  candidate_pool: '复用上一轮候选', rrf: 'RRF 融合及候选补回', catalog: '读取商品目录', prefilter: '非价格条件初筛',
  quote: '取得展示报价', filter: '校验完整约束', dedup: '候选去重', colbert: 'ColBERT 粗排',
  colbert_queue: '粗排排队', ce: '交叉编码器精排', ce_queue: '精排排队', din: 'DIN 个性化排序',
  din_queue: '个性化排序排队', final_rank: '合并最终排序', rrf_fallback: '采用融合顺序',
  historical_encode: 'DPR 编码调用', historical_pq: '查询向量传至 CPU 及 Faiss 搜索',
  historical_vectors: '读取原始向量及传至 GPU', ann_total: 'ANN 检索总耗时',
}
const states: Record<string, string> = { complete: '完成', cached: '命中缓存', skipped: '跳过',
  partial_cache: '部分命中缓存', interrupted: '中断', partial: '部分完成', fallback: '降级', recorded: '历史实测' }
const reasons: Record<string, string> = { no_candidates: '无候选', rrf_shortlist: '低延迟模式', no_history: '无适用历史' }
function duration(seconds: number | null) {
  if (seconds == null) return '—'
  if (seconds < 0.0001) return '< 0.1 ms'
  return seconds < 1 ? (seconds * 1000).toFixed(1) + ' ms' : seconds.toFixed(3) + ' s'
}
export function RetrievalTimings({ steps, chronological = false }: { steps?: RetrievalStep[]; chronological?: boolean }) {
  if (!steps?.length) return null
  const queries = chronological ? [null] : [...new Set(steps.map(row => row.query))]
  return <details className="retrieval-timings">
    <summary>{chronological ? '展开检索执行明细' : '检索分步耗时'}</summary>
    <p>{chronological ? '按记录顺序展示。并行任务的结束记录可能晚于下一步开始。' : '召回总等待按实际经过时间记录。并行路线会重叠，工具总耗时包含排队和内部步骤。'}</p>
    {queries.map(query => <div key={query ?? 'all'}>{query != null && <strong>{query}</strong>}
      <table><thead><tr>{chronological && <th>查询</th>}<th>步骤</th><th>状态</th><th>本轮耗时</th></tr></thead>
        <tbody>{steps.filter(row => query == null || row.query === query).map((row, i) => <tr key={i}>
          {chronological && <td>{row.query}</td>}
          <td>{labels[row.step] ?? row.step}</td><td>{states[row.status] ?? row.status}
            {row.reason && reasons[row.reason] && ' · '+reasons[row.reason]}</td><td>{duration(row.seconds)}</td>
        </tr>)}</tbody>
      </table></div>)}
  </details>
}
