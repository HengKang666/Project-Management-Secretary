import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, AutoComplete, Button, Card, Empty, Input, Select, Space, Tabs, Typography, message,
} from 'antd'
import {
  blankCalc, blankSource, blankStep, flowApi,
} from '../api/flows'
import type { ColumnMeta, Cond, FlowError, WfCalc, WfSource, WfSpec, WfStep } from '../api/flows'

const { Text } = Typography
const OP_LABEL: Record<string, string> = {
  isnull: '为空', notnull: '不为空', eq: '等于', ne: '不等于', gt: '大于', ge: '大于等于',
  lt: '小于', le: '小于等于', in: '属于', notin: '不属于', contains: '包含',
  starts: '开头是', ends: '结尾是',
}
const OP_OPTIONS = Object.entries(OP_LABEL).map(([value, label]) => ({ value, label }))
const NO_VALUE = new Set(['isnull', 'notnull'])

type StepView = { name?: string; source: WfSource; calc: WfCalc }

/** 五段配置的表单。改完由外层存盘，文档会按新配置重写。
 *  多步：左侧一页一步（每步带取数与计算），判断与回填固定在最后两页。 */
export default function SpecForm({ spec, onChange, errors }: {
  spec: WfSpec
  onChange: (next: WfSpec) => void
  errors: FlowError[]
}) {
  const [tables, setTables] = useState<Record<string, { name: string; comment: string; key: string[] }[]>>({})
  const [cols, setCols] = useState<Record<string, ColumnMeta[]>>({})
  const [tkeys, setTkeys] = useState<Record<string, string[]>>({})
  const [pick, setPick] = useState(0)

  const steps: WfStep[] = useMemo(
    () => (Array.isArray(spec.steps) ? spec.steps.filter((s) => s && typeof s === 'object') : []),
    [spec.steps],
  )
  const multi = steps.length > 0
  const cur = Math.min(pick, Math.max(0, steps.length - 1))
  const editing: StepView = multi ? steps[cur] : spec
  const lastCalc: WfCalc = multi ? steps[steps.length - 1].calc : spec.calc

  const loadTables = useCallback(async (db: string) => {
    if (tables[db]) return
    try {
      const r = await flowApi.metaTables(db)
      setTables((prev) => ({ ...prev, [db]: r.items }))
    } catch (e) { message.error((e as Error).message) }
  }, [tables])

  const loadCols = useCallback(async (db: string, table: string) => {
    const key = db + '/' + table
    if (!table || cols[key]) return
    try {
      const r = await flowApi.metaColumns(db, table)
      setCols((prev) => ({ ...prev, [key]: r.columns }))
      setTkeys((prev) => ({ ...prev, [key]: r.key || [] }))
    } catch (e) { message.error((e as Error).message) }
  }, [cols])

  useEffect(() => {
    void loadTables(editing.source.db)
    for (const t of editing.source.tables) void loadCols(editing.source.db, t.table)
    if (spec.write.table) void loadCols(spec.write.db, spec.write.table)
  }, [editing.source.db, editing.source.tables, spec.write.db, spec.write.table, loadCols, loadTables])

  const edit = (fn: (s: WfSpec, t: StepView) => void) => {
    const next = JSON.parse(JSON.stringify(spec)) as WfSpec
    const list = Array.isArray(next.steps) ? next.steps : []
    const target: StepView = list.length ? list[Math.min(cur, list.length - 1)] : next
    fn(next, target)
    onChange(next)
  }

  const tableOpts = (db: string) => (tables[db] || []).map((t) => ({
    value: t.name,
    label: t.comment ? `${t.name}（${t.comment}）` : t.name,
  }))

  const colOpts = (db: string, table: string) =>
    (cols[db + '/' + table] || []).map((c) => ({
      value: c.name,
      label: c.comment ? `${c.name}（${c.comment}）` : c.name,
    }))

  const sourceRefs = useMemo(() => {
    const out: { value: string; label: string }[] = []
    const plain: Record<string, number> = {}
    for (const t of editing.source.tables) {
      for (const c of t.columns) {
        plain[c] = (plain[c] || 0) + 1
        out.push({ value: `${t.alias}.${c}`, label: `${t.alias}.${c}` })
      }
    }
    for (const [c, n] of Object.entries(plain)) {
      if (n === 1) out.push({ value: c, label: c })
    }
    // 多步：上游步骤的结果也能引用，写成 步骤名.结果名
    for (const up of editing.source.from || []) {
      const one = steps.find((s) => s.name === up)
      if (!one) continue
      const names = [...one.calc.grain.map((g) => g.name), ...one.calc.fields.map((f) => f.name)]
      for (const n of names) if (n) out.push({ value: `${up}.${n}`, label: `${up}.${n}` })
    }
    if ((editing.source.from || []).length > 1) {
      out.push(...lastCalc.grain.map((g) => ({ value: g.name, label: g.name })))
    }
    return out
  }, [editing.source.tables, editing.source.from, steps, lastCalc])

  const resultNames = useMemo(() => {
    const names: string[] = []
    for (const g of lastCalc.grain) if (g.name) names.push(g.name)
    for (const f of lastCalc.fields) if (f.name) names.push(f.name)
    return names
  }, [lastCalc])

  const valueChoices = useMemo(
    () => [...resultNames.map((n) => ({ value: n, label: n })),
      ...sourceRefs.map((r) => ({ value: r.value, label: r.label })),
      { value: 'hit', label: 'hit（命中）' }, { value: 'tier', label: 'tier（档位）' }],
    [resultNames, sourceRefs],
  )

  const errOf = (section: string) => errors.filter((x) => x.section === section)

  // ── 这一步从哪来 ──────────────────────────────────────────────────────
  const fromList = editing.source.from || []
  const mode = fromList.length > 1 ? 'union' : fromList.length === 1 ? 'step' : 'tables'
  const earlier = steps.slice(0, cur).map((s) => ({ value: s.name, label: s.name })).filter((o) => o.value)

  const stepHead = !multi ? null : (
    <Card size="small" title="这一步是谁" extra={
      <Space>
        <Button size="small" disabled={cur === 0} onClick={() => {
          edit((s) => {
            const list = s.steps || []
            const [one] = list.splice(cur, 1)
            list.splice(cur - 1, 0, one)
          })
          setPick(Math.max(0, cur - 1))
        }}>上移</Button>
        <Button size="small" danger disabled={steps.length < 2} onClick={() => {
          edit((s) => { (s.steps || []).splice(cur, 1) })
          setPick(Math.max(0, cur - 1))
        }}>删这一步</Button>
      </Space>
    }>
      <Space direction="vertical" style={{ width: '100%' }}>
        <Space wrap>
          <Text type="secondary">步骤名</Text>
          <Input value={editing.name || ''} style={{ width: 160 }} placeholder="如 项目基准"
            onChange={(e) => edit((_s, t) => { t.name = e.target.value })} />
          <Text type="secondary">数据从哪来</Text>
          <Select value={mode} style={{ width: 170 }}
            onChange={(v) => edit((_s, t) => {
              if (v === 'tables') delete t.source.from
              else if (v === 'step') t.source.from = earlier.length ? [earlier[0].value] : []
              else t.source.from = earlier.map((o) => o.value)
            })}
            options={[{ value: 'tables', label: '从库里取' },
              { value: 'step', label: '接前面某一步' },
              { value: 'union', label: '合并前面几步' }]} />
          {mode !== 'tables' && (
            <Select mode={mode === 'union' ? 'multiple' : undefined} allowClear
              style={{ minWidth: 240 }} placeholder="选上游步骤"
              value={mode === 'union' ? fromList : fromList[0]}
              options={earlier}
              onChange={(v) => edit((_s, t) => {
                t.source.from = Array.isArray(v) ? v : (v ? [v as string] : [])
              })} />
          )}
        </Space>
        {mode !== 'tables' && (
          <Text type="secondary">
            下面的关联与筛选照旧写：关联左边写「步骤名.结果名」，右边写这一步要带进来的表或步骤。
          </Text>
        )}
      </Space>
    </Card>
  )

  // ── 取数 ──────────────────────────────────────────────────────────────
  const sourcePanel = (
    <Space direction="vertical" style={{ width: '100%' }} size="middle">
      <ErrBox list={errOf('source')} />
      {stepHead}
      <Card size="small" title="从哪个库取">
        <Space>
          <Select value={editing.source.db} style={{ width: 140 }}
            onChange={(v) => edit((_s, t) => { t.source.db = v; t.source.tables = []; t.source.joins = [] })}
            options={[{ value: 'biz', label: '业务库' }, { value: 'fw', label: '预警库' }]} />
          <Text type="secondary">换库会清空已选的表</Text>
        </Space>
      </Card>

      <Card size="small" title={mode === 'tables' ? '来源表' : '要带进来的表'} extra={
        <Button size="small" onClick={() => edit((_s, t) => {
          t.source.tables.push({ table: '', alias: 't' + (t.source.tables.length + 1), columns: [] })
        })}>加一张表</Button>}>
        <Space direction="vertical" style={{ width: '100%' }}>
          {editing.source.tables.map((t, i) => (
            <Card key={i} size="small" type="inner"
              title={<Space>
                <Text code>{t.alias || '—'}</Text>
                <AutoComplete value={t.table} options={tableOpts(editing.source.db)} style={{ width: 320 }}
                  placeholder="选表" filterOption
                  onChange={(v) => edit((_s, x) => { x.source.tables[i].table = v; x.source.tables[i].columns = [] })} />
                <Button size="small" danger onClick={() => edit((_s, x) => { x.source.tables.splice(i, 1) })}>删</Button>
              </Space>}>
              <Space direction="vertical" style={{ width: '100%' }}>
                <Space>
                  <Text type="secondary">别名</Text>
                  <Input value={t.alias} style={{ width: 100 }}
                    onChange={(e) => edit((_s, x) => { x.source.tables[i].alias = e.target.value })} />
                  <Text type="secondary">最多取</Text>
                  <Select value={editing.source.limit} style={{ width: 130 }}
                    onChange={(v) => edit((_s, x) => { x.source.limit = v })}
                    options={[1000, 10000, 200000, 500000].map((v) => ({ value: v, label: `${v} 行` }))} />
                </Space>
                <Select mode="multiple" allowClear style={{ width: '100%' }} placeholder="取哪些列"
                  value={t.columns} options={colOpts(editing.source.db, t.table)}
                  onChange={(v) => edit((_s, x) => { x.source.tables[i].columns = v })} />
              </Space>
            </Card>
          ))}
          {!editing.source.tables.length && (
            <Empty description={mode === 'tables' ? '还没选表' : '不关联表就留空'} />)}
        </Space>
      </Card>

      <Card size="small" title="关联" extra={
        <Button size="small" onClick={() => edit((_s, t) => { t.source.joins.push({ left: '', right: '', type: 'inner' }) })}>
          加一条
        </Button>}>
        <Space direction="vertical" style={{ width: '100%' }}>
          {editing.source.joins.map((j, i) => (
            <Space key={i} wrap>
              <AutoComplete value={j.left} options={sourceRefs} style={{ width: 240 }}
                placeholder="主表.列" onChange={(v) => edit((_s, x) => { x.source.joins[i].left = v })} />
              <Text>=</Text>
              <AutoComplete value={j.right} options={sourceRefs} style={{ width: 240 }}
                placeholder="附表.列" onChange={(v) => edit((_s, x) => { x.source.joins[i].right = v })} />
              <Select value={j.type} style={{ width: 100 }}
                onChange={(v) => edit((_s, x) => { x.source.joins[i].type = v })}
                options={[{ value: 'inner', label: '内连' }, { value: 'left', label: '左连' }]} />
              <AutoComplete value={j.collate || ''} style={{ width: 200 }} placeholder="排序规则（可空）"
                options={['utf8mb4_general_ci', 'utf8mb4_0900_ai_ci', 'utf8mb4_unicode_ci']
                  .map((v) => ({ value: v, label: v }))}
                onChange={(v) => edit((_s, x) => {
                  if (v) x.source.joins[i].collate = v
                  else delete x.source.joins[i].collate
                })} />
              <Button size="small" danger onClick={() => edit((_s, x) => { x.source.joins.splice(i, 1) })}>删</Button>
            </Space>
          ))}
          {!editing.source.joins.length && <Text type="secondary">不关联就留空</Text>}
        </Space>
      </Card>

      <Card size="small" title="排掉哪些行" extra={
        <Space>
          <Select size="small" value={editing.source.filter.op} style={{ width: 90 }}
            onChange={(v) => edit((_s, x) => { x.source.filter.op = v })}
            options={[{ value: 'AND', label: '全部满足' }, { value: 'OR', label: '任一满足' }]} />
          <Button size="small" onClick={() => edit((_s, x) => {
            x.source.filter.items.push({ kind: 'cond', ref: '', op: 'notnull', value: '' })
          })}>加一条</Button>
        </Space>
      }>
        <Space direction="vertical" style={{ width: '100%' }}>
          {editing.source.filter.items.map((c, i) => {
            const cond = c as Cond
            return (
              <Space key={i} wrap>
                <AutoComplete value={cond.ref} options={sourceRefs} style={{ width: 260 }} placeholder="选列"
                  onChange={(v) => edit((_s, x) => { (x.source.filter.items[i] as Cond).ref = v })} />
                <Select value={cond.op} style={{ width: 130 }} options={OP_OPTIONS}
                  onChange={(v) => edit((_s, x) => { (x.source.filter.items[i] as Cond).op = v })} />
                {!NO_VALUE.has(cond.op) && (
                  <Input value={String(cond.value ?? '')} style={{ width: 200 }} placeholder="值"
                    onChange={(e) => edit((_s, x) => { (x.source.filter.items[i] as Cond).value = e.target.value })} />
                )}
                <Button size="small" danger onClick={() => edit((_s, x) => { x.source.filter.items.splice(i, 1) })}>删</Button>
              </Space>
            )
          })}
          {!editing.source.filter.items.length && <Text type="secondary">不排除就留空</Text>}
        </Space>
      </Card>
    </Space>
  )

  // ── 计算 ──────────────────────────────────────────────────────────────
  const calcPanel = (
    <Space direction="vertical" style={{ width: '100%' }} size="middle">
      <ErrBox list={errOf('calc')} />
      {stepHead}
      <Card size="small" title="一行代表什么（分组列）" extra={
        <Button size="small" onClick={() => edit((_s, t) => { t.calc.grain.push({ name: '', ref: '' }) })}>加一列</Button>
      }>
        <Space direction="vertical" style={{ width: '100%' }}>
          {editing.calc.grain.map((g, i) => {
            const fixed = 'value' in g && !g.ref
            return (
              <Space key={i} wrap>
                <Input value={g.name} placeholder="结果里的名字" style={{ width: 180 }}
                  onChange={(e) => edit((_s, x) => { x.calc.grain[i].name = e.target.value })} />
                <Select size="small" value={fixed ? 'value' : 'ref'} style={{ width: 100 }}
                  onChange={(v) => edit((_s, x) => {
                    if (v === 'value') { delete x.calc.grain[i].ref; x.calc.grain[i].value = '' }
                    else { delete x.calc.grain[i].value; x.calc.grain[i].ref = '' }
                  })}
                  options={[{ value: 'ref', label: '取一列' }, { value: 'value', label: '固定值' }]} />
                {fixed ? (
                  <Input value={String(g.value ?? '')} style={{ width: 280 }} placeholder="如 station"
                    onChange={(e) => edit((_s, x) => { x.calc.grain[i].value = e.target.value })} />
                ) : (
                  <AutoComplete value={g.ref || ''} options={sourceRefs} style={{ width: 280 }} placeholder="取哪一列"
                    onChange={(v) => edit((_s, x) => { x.calc.grain[i].ref = v })} />
                )}
                <Button size="small" danger onClick={() => edit((_s, x) => { x.calc.grain.splice(i, 1) })}>删</Button>
              </Space>
            )
          })}
        </Space>
      </Card>

      <Card size="small" title="计算列" extra={
        <Button size="small" onClick={() => edit((_s, t) => { t.calc.fields.push({ name: '', expr: '' }) })}>加一列</Button>
      }>
        <Space direction="vertical" style={{ width: '100%' }}>
          {editing.calc.fields.map((f, i) => (
            <Space key={i} wrap align="start">
              <Input value={f.name} placeholder="列名，如 P" style={{ width: 140 }}
                onChange={(e) => edit((_s, x) => { x.calc.fields[i].name = e.target.value })} />
              <Text>=</Text>
              <Input.TextArea value={f.expr} autoSize={{ minRows: 1, maxRows: 4 }} style={{ width: 460 }}
                placeholder='如 datediff(t1.due_date, today()) 或 "红" if P <= 25 else "黄"'
                onChange={(e) => edit((_s, x) => { x.calc.fields[i].expr = e.target.value })} />
              <Button size="small" danger onClick={() => edit((_s, x) => { x.calc.fields.splice(i, 1) })}>删</Button>
            </Space>
          ))}
          <Text type="secondary">
            能用：列名、数字、+ − × ÷、today()、datediff(a,b)、round、coalesce、sum/avg/min/max/count、
            条件写法 a if 条件 else b；多步还有 monthkey(d)、addmonths(d,n)、year(d)、rank(层, 分数)
          </Text>
        </Space>
      </Card>

      <Card size="small" title="同一个对象多行怎么办">
        <Space>
          <Select value={editing.calc.row_policy} style={{ width: 180 }}
            onChange={(v) => edit((_s, t) => { t.calc.row_policy = v })}
            options={[{ value: 'first', label: '取第一行' }, { value: 'latest', label: '取最新一行' },
              { value: 'max', label: '取该列最大的' }, { value: 'min', label: '取该列最小的' }]} />
          {editing.calc.row_policy !== 'first' && (
            <>
              <Text type="secondary">按哪列</Text>
              <AutoComplete value={editing.calc.order_ref} options={sourceRefs} style={{ width: 280 }}
                onChange={(v) => edit((_s, t) => { t.calc.order_ref = v })} />
            </>
          )}
        </Space>
      </Card>

      <Card size="small" title="算完之后只留哪些行" extra={
        <Button size="small" onClick={() => edit((_s, t) => {
          if (!t.calc.having) t.calc.having = { op: 'AND', items: [] }
          t.calc.having.items.push({ kind: 'cond', ref: '', op: 'ge', value: '' })
        })}>加一条</Button>
      }>
        <Space direction="vertical" style={{ width: '100%' }}>
          {(editing.calc.having?.items || []).map((c, i) => {
            const cond = c as Cond
            return (
              <Space key={i} wrap>
                <AutoComplete value={cond.ref} options={resultNames.map((n) => ({ value: n, label: n }))}
                  style={{ width: 240 }} placeholder="算出来的名字"
                  onChange={(v) => edit((_s, x) => {
                    if (x.calc.having) (x.calc.having.items[i] as Cond).ref = v
                  })} />
                <Select value={cond.op} style={{ width: 130 }} options={OP_OPTIONS}
                  onChange={(v) => edit((_s, x) => {
                    if (x.calc.having) (x.calc.having.items[i] as Cond).op = v
                  })} />
                {!NO_VALUE.has(cond.op) && (
                  <Input value={String(cond.value ?? '')} style={{ width: 160 }} placeholder="值"
                    onChange={(e) => edit((_s, x) => {
                      if (x.calc.having) (x.calc.having.items[i] as Cond).value = e.target.value
                    })} />
                )}
                <Button size="small" danger onClick={() => edit((_s, x) => {
                  if (x.calc.having) x.calc.having.items.splice(i, 1)
                })}>删</Button>
              </Space>
            )
          })}
          <Text type="secondary">
            这里能引用这一步算出来的名字（分组列与计算列）。比如有效项数小于 4 不写行，就写一条「有效项数 大于等于 4」。
          </Text>
        </Space>
      </Card>
    </Space>
  )

  // ── 判断 ──────────────────────────────────────────────────────────────
  const judgePanel = (
    <Space direction="vertical" style={{ width: '100%' }} size="middle">
      <ErrBox list={errOf('judge')} />
      <Alert type="info" showIcon message="从上往下匹配，第一条成立的结论就是答案" />
      {spec.judge.rules.map((r, ri) => (
        <Card key={ri} size="small" title={`第 ${ri + 1} 条`} extra={
          <Space>
            <Select size="small" value={r.op || 'AND'} style={{ width: 110 }}
              onChange={(v) => edit((s) => { s.judge.rules[ri].op = v })}
              options={[{ value: 'AND', label: '全部满足' }, { value: 'OR', label: '任一满足' }]} />
            <Button size="small" danger onClick={() => edit((s) => { s.judge.rules.splice(ri, 1) })}>删</Button>
          </Space>
        }>
          <Space direction="vertical" style={{ width: '100%' }}>
            {r.when.map((c, ci) => (
              <Space key={ci} wrap>
                <AutoComplete value={c.ref} options={valueChoices} style={{ width: 240 }} placeholder="条件列"
                  onChange={(v) => edit((s) => { s.judge.rules[ri].when[ci].ref = v })} />
                <Select value={c.op} style={{ width: 120 }} options={OP_OPTIONS}
                  onChange={(v) => edit((s) => { s.judge.rules[ri].when[ci].op = v })} />
                {!NO_VALUE.has(c.op) && (
                  <Input value={String(c.value ?? '')} style={{ width: 160 }} placeholder="值"
                    onChange={(e) => edit((s) => { s.judge.rules[ri].when[ci].value = e.target.value })} />
                )}
                <Button size="small" danger
                  onClick={() => edit((s) => { s.judge.rules[ri].when.splice(ci, 1) })}>删</Button>
              </Space>
            ))}
            <Button size="small" onClick={() => edit((s) => {
              s.judge.rules[ri].when.push({ ref: '', op: 'eq', value: '' })
            })}>加条件</Button>
            <Space>
              <Text strong>则</Text>
              <Select value={r.then.hit ? 'hit' : 'miss'} style={{ width: 120 }}
                onChange={(v) => edit((s) => { s.judge.rules[ri].then.hit = v === 'hit' })}
                options={[{ value: 'hit', label: '命中' }, { value: 'miss', label: '不命中' }]} />
              <Text type="secondary">档位</Text>
              <Input value={r.then.tier} style={{ width: 140 }} placeholder="如 high"
                onChange={(e) => edit((s) => { s.judge.rules[ri].then.tier = e.target.value })} />
            </Space>
          </Space>
        </Card>
      ))}
      <Button onClick={() => edit((s) => {
        s.judge.rules.push({ when: [{ ref: '', op: 'eq', value: '' }], op: 'AND',
          then: { hit: true, tier: '' } })
      })}>加一条规则</Button>
      <Card size="small" title="都不命中时">
        <Space>
          <Select value={spec.judge.default.hit ? 'hit' : 'miss'} style={{ width: 120 }}
            onChange={(v) => edit((s) => { s.judge.default.hit = v === 'hit' })}
            options={[{ value: 'hit', label: '命中' }, { value: 'miss', label: '不命中' }]} />
          <Text type="secondary">档位</Text>
          <Input value={spec.judge.default.tier} style={{ width: 140 }} placeholder="如 low"
            onChange={(e) => edit((s) => { s.judge.default.tier = e.target.value })} />
        </Space>
      </Card>
    </Space>
  )

  // ── 回填 ──────────────────────────────────────────────────────────────
  const writePanel = (
    <Space direction="vertical" style={{ width: '100%' }} size="middle">
      <ErrBox list={errOf('write')} />
      <Card size="small" title="写到哪张表">
        <Space wrap>
          <Select value={spec.write.db} style={{ width: 140 }}
            onChange={(v) => edit((s) => { s.write.db = v; s.write.table = ''; s.write.key = [] })}
            options={[{ value: 'biz', label: '业务库' }, { value: 'fw', label: '预警库' }]} />
          <AutoComplete value={spec.write.table} options={tableOpts(spec.write.db)} style={{ width: 340 }}
            placeholder="选目标表" onChange={(v) => edit((s) => { s.write.table = v; s.write.key = [] })} />
          <Select value={spec.write.mode} style={{ width: 200 }}
            onChange={(v) => edit((s) => { s.write.mode = v })}
            options={[{ value: 'update', label: '只更新已有行' },
              { value: 'upsert', label: '有则更新，没有就插入' },
              { value: 'insert', label: '只插入新行' }]} />
        </Space>
        {spec.write.table && (
          <div style={{ marginTop: 8 }}>
            <Text type="secondary">
              推荐匹配键：{(tkeys[spec.write.db + '/' + spec.write.table] || []).join('、') || '（这张表没有唯一键）'}
            </Text>
            <Button size="small" style={{ marginLeft: 8 }} onClick={() => edit((s) => {
              const keys = tkeys[s.write.db + '/' + s.write.table] || []
              s.write.key = keys.map((k) => ({ target: k, from: k }))
            })}>用推荐键</Button>
          </div>
        )}
      </Card>

      <Card size="small" title="按什么键对上" extra={
        <Button size="small" onClick={() => edit((s) => { s.write.key.push({ target: '', from: '' }) })}>加一个</Button>
      }>
        <Space direction="vertical" style={{ width: '100%' }}>
          {spec.write.key.map((k, i) => (
            <Space key={i} wrap>
              <Text type="secondary">目标列</Text>
              <AutoComplete value={k.target} options={colOpts(spec.write.db, spec.write.table)}
                style={{ width: 220 }} onChange={(v) => edit((s) => { s.write.key[i].target = v })} />
              <Text>=</Text>
              <AutoComplete value={k.from} options={valueChoices} style={{ width: 260 }}
                placeholder="取哪个结果"
                onChange={(v) => edit((s) => { s.write.key[i].from = v })} />
              <Button size="small" danger onClick={() => edit((s) => { s.write.key.splice(i, 1) })}>删</Button>
            </Space>
          ))}
          {!spec.write.key.length && <Text type="secondary">至少要一个匹配键</Text>}
        </Space>
      </Card>

      <Card size="small" title="回填哪几列" extra={
        <Button size="small" onClick={() => edit((s) => { s.write.map.push({ target: '', from: '' }) })}>加一列</Button>
      }>
        <Space direction="vertical" style={{ width: '100%' }}>
          {spec.write.map.map((m, i) => {
            const byValue = m.from === undefined || m.from === ''
            return (
              <Space key={i} wrap>
                <Text type="secondary">目标列</Text>
                <AutoComplete value={m.target} options={colOpts(spec.write.db, spec.write.table)}
                  style={{ width: 220 }} onChange={(v) => edit((s) => { s.write.map[i].target = v })} />
                <Text>=</Text>
                <Select size="small" value={byValue ? 'value' : 'from'} style={{ width: 90 }}
                  onChange={(v) => edit((s) => {
                    if (v === 'value') { delete s.write.map[i].from; s.write.map[i].value = '' }
                    else { delete s.write.map[i].value; s.write.map[i].from = '' }
                  })}
                  options={[{ value: 'from', label: '取结果' }, { value: 'value', label: '填固定值' }]} />
                {byValue ? (
                  <Input value={String(m.value ?? '')} style={{ width: 220 }} placeholder="固定值"
                    onChange={(e) => edit((s) => { s.write.map[i].value = e.target.value })} />
                ) : (
                  <AutoComplete value={m.from} options={valueChoices} style={{ width: 260 }}
                    onChange={(v) => edit((s) => { s.write.map[i].from = v })} />
                )}
                <Button size="small" danger onClick={() => edit((s) => { s.write.map.splice(i, 1) })}>删</Button>
              </Space>
            )
          })}
          {!spec.write.map.length && <Text type="secondary">至少要回填一列</Text>}
        </Space>
      </Card>
      <Text type="secondary">本轮没算到的行保留原值不动。</Text>
    </Space>
  )

  const sections = multi
    ? [
      ...steps.map((s, i) => ({
        key: 'step' + i,
        label: `${i + 1}. ${s.name || '未命名'}`,
        children: (
          <Space direction="vertical" style={{ width: '100%' }} size="middle">
            {i === cur ? <>{sourcePanel}{calcPanel}</> : <Text type="secondary">切到这一步才编辑</Text>}
          </Space>
        ),
      })),
      { key: 'judge', label: '判断', children: judgePanel },
      { key: 'write', label: '回填', children: writePanel },
    ]
    : [
      { key: 'source', label: '① 取数', children: sourcePanel },
      { key: 'calc', label: '② 计算', children: calcPanel },
      { key: 'judge', label: '③ 判断', children: judgePanel },
      { key: 'write', label: '④ 回填', children: writePanel },
    ]

  const activeKey = multi ? 'step' + cur : undefined

  return (
    <div>
      <Space style={{ marginBottom: 8 }}>
        {!multi ? (
          <Button size="small" onClick={() => edit((s) => {
            s.steps = [{ name: '第 1 步', source: s.source, calc: s.calc }]
            s.source = blankSource()
            s.calc = blankCalc()
          })}>拆成多步</Button>
        ) : (
          <>
            <Button size="small" onClick={() => {
              edit((s) => { (s.steps || []).push(blankStep('第 ' + ((s.steps?.length || 0) + 1) + ' 步')) })
              setPick(steps.length)
            }}>加一步</Button>
            <Text type="secondary">左侧一页一步；下游用「接前面某一步」指过去，判断与回填写在最后两页</Text>
          </>
        )}
      </Space>
      <Tabs tabPosition="left" activeKey={activeKey} items={sections} style={{ minHeight: 520 }}
        onChange={(k) => { if (k.startsWith('step')) setPick(Number(k.slice(4))) }} />
    </div>
  )
}

function ErrBox({ list }: { list: FlowError[] }) {
  if (!list.length) return null
  return <Alert type="warning" showIcon message={`这一节还有 ${list.length} 处没填对`}
    description={list.map((e) => e.message).join('；')} />
}
