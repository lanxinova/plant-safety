import { useEffect, useState } from 'react'
import { Button, Drawer, Dropdown, Form, Input, InputNumber, Modal, Radio, Select, Space, Table, Tabs, Typography, message } from 'antd'
import { chemicalApi, safetyCheckApi } from '../api'
import { hasMinRole, useAuthStore } from '../stores/auth'
import type { ChemicalAssessment, ChemicalMaterial, ChemicalMaterialInput, ChemicalMovement, ChemicalRisk, HazardLevel, SafetyCheckRecord } from '../types'

const required = [{ required: true, message: '请填写此项' }]
const fields = [
  ['code', '台账编号', 50], ['name', '物料名称', 100], ['location', '存放位置', 100],
  ['custodian', '责任班组', 50], ['sds_reference', '安全技术说明书编号及版本', 100],
] as const
const checks = [
  ['sds_checked', '安全技术说明书版本'], ['label_checked', '包装标签与台账'], ['authorization_checked', '作业授权记录'],
] as const

function showError(error: unknown) {
  const detail = (error as { detail?: unknown })?.detail
  message.error(typeof detail === 'string' ? detail : '操作失败，请核对输入并刷新重试')
}

function MaterialDetail({ material, refresh, close }: { material: ChemicalMaterial; refresh: () => void; close: () => void }) {
  const canWrite = hasMinRole(useAuthStore(s => s.role), 'OPERATOR')
  const [action, setAction] = useState<'movement' | 'assessment'>()
  const [catalog, setCatalog] = useState<ChemicalRisk[]>([])
  const [selectedRisks, setSelectedRisks] = useState<ChemicalRisk['kind'][]>([])
  useEffect(() => { chemicalApi.risks().then(r => setCatalog(r.data)).catch(showError) }, [])
  const [requestId, setRequestId] = useState('')
  const [saving, setSaving] = useState(false)
  const [tab, setTab] = useState('movements')
  const [page, setPage] = useState(1)
  const [total, setTotal] = useState(0)
  const [movements, setMovements] = useState<ChemicalMovement[]>([])
  const [records, setRecords] = useState<SafetyCheckRecord[]>([])
  const [tick, setTick] = useState(0)
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let active = true
    setLoading(true)
    const load = async () => {
      if (tab === 'movements') {
        const { data } = await chemicalApi.movements(material.id, page)
        if (active) { setMovements(data.items); setTotal(data.total) }
      } else {
        const { data } = await chemicalApi.assessments(material.id, page)
        if (active) { setRecords(data.items); setTotal(data.total) }
      }
    }
    load().catch(showError).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [material.id, tab, page, tick])

  async function save(fn: () => Promise<unknown>) {
    setSaving(true)
    try {
      await fn()
      setAction(undefined)
      setPage(1)
      setTick(t => t + 1)
      refresh()
    } catch (error) { showError(error); refresh() }
    finally { setSaving(false) }
  }
  const paging = { current: page, pageSize: 20, total, showSizeChanger: false, onChange: setPage }
  return <Drawer open width={760} onClose={close} title={material.code + ' · ' + material.name}>
    <Typography.Paragraph>库存 {material.balance} 件 · {material.location} · {material.custodian}</Typography.Paragraph>
    <Typography.Paragraph>安全技术说明书 {material.sds_reference} · 登记人 {material.created_by}</Typography.Paragraph>
    {canWrite && <Space>
      <Button onClick={() => { setAction('movement'); setTab('movements'); setPage(1) }}>登记出入库</Button>
      <Button type="primary" onClick={() => { setSelectedRisks([]); setRequestId(crypto.randomUUID()); setAction('assessment'); setTab('assessments'); setPage(1) }}>登记作业核查</Button>
    </Space>}
    <Tabs activeKey={tab} onChange={v => { setTab(v); setPage(1) }} items={[
      { key: 'movements', label: '库存流水' }, { key: 'assessments', label: '作业核查记录' },
    ]} />
    {tab === 'movements' ? <Table rowKey="id" loading={loading} dataSource={movements} pagination={paging} columns={[
      { title: '日期（UTC）', dataIndex: 'created_at' }, { title: '变动件数', dataIndex: 'delta' },
      { title: '结余', dataIndex: 'balance' }, { title: '事由', dataIndex: 'reason' }, { title: '经办人', dataIndex: 'actor' },
    ]} /> : <Table rowKey="id" loading={loading} dataSource={records} pagination={paging} columns={[
      { title: '日期（UTC）', dataIndex: 'completed_at' }, { title: '作业', dataIndex: 'summary' },
      { title: '核查人', dataIndex: 'inspector' }, { title: '缺项数', dataIndex: 'nonconformant_count' },
    ]} expandable={{ expandedRowRender: r => r.result_items.map(item => <p key={item.seq}>
      {item.content}{item.standard && ' · ' + item.standard} · {item.conformant ? '符合' : '缺项'}
      {item.hazard_id && ' · 隐患 #' + item.hazard_id}
      {!item.conformant && !item.hazard_id && canWrite && <Dropdown menu={{
        items: [{ key: 'GENERAL', label: '一般隐患' }, { key: 'MAJOR', label: '重大隐患' }],
        onClick: ({ key }) => save(() => safetyCheckApi.convertHazard(r.id, item.seq, 'CHEMICAL_HAZARD', key as HazardLevel)),
      }}><Button size="small" disabled={saving}>选择等级并转隐患</Button></Dropdown>}
    </p>) }} />}
    <Modal open={!!action} title={action === 'movement' ? '登记出入库' : '登记作业核查'} footer={null}
      onCancel={() => setAction(undefined)} destroyOnClose>
      {action === 'movement' ? <Form layout="vertical" onFinish={(v: {delta: number; reason: string}) =>
        save(() => chemicalApi.move(material.id, { ...v, revision: material.revision }))}>
        <Form.Item name="delta" label="包装件数（入库为正，出库为负）" rules={required}><InputNumber precision={0} /></Form.Item>
        <Form.Item name="reason" label="事由" rules={required}><Input maxLength={200} /></Form.Item>
        <Button htmlType="submit" type="primary" loading={saving}>保存流水</Button>
      </Form> : <Form layout="vertical" onFinish={({ kinds, controls, ...v }: Omit<ChemicalAssessment, 'request_id' | 'risks'> & {
          kinds: ChemicalRisk['kind'][]; controls: Record<string, boolean>
        }) => save(() => chemicalApi.assess(material.id, { ...v, request_id: requestId,
          risks: kinds.map(kind => ({ kind, control_checked: controls[kind] })) }))}>
        <Form.Item name="work" label="作业名称" rules={required}><Input maxLength={200} /></Form.Item>
        <Form.Item name="kinds" label="本次作业涉及的风险" rules={required}>
          <Select mode="multiple" onChange={setSelectedRisks} options={catalog.map(risk => ({ value: risk.kind, label: risk.label }))} />
        </Form.Item>
        {catalog.filter(risk => selectedRisks.includes(risk.kind)).map(risk =>
          <Form.Item key={risk.kind} name={['controls', risk.kind]} label={risk.measure} rules={required}>
            <Radio.Group options={[{ value: true, label: '已核对' }, { value: false, label: '缺项' }]} />
          </Form.Item>)}
        {checks.map(([name, label]) => <Form.Item key={name} name={name} label={label} rules={required}>
          <Radio.Group options={[{ value: true, label: '已核对' }, { value: false, label: '缺项' }]} />
        </Form.Item>)}
        <Button htmlType="submit" type="primary" loading={saving}>保存核查</Button>
      </Form>}
    </Modal>
  </Drawer>
}

export default function ChemicalSafety() {
  const canCreate = hasMinRole(useAuthStore(s => s.role), 'SAFETY_OFFICER')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<number>()
  const [rows, setRows] = useState<ChemicalMaterial[]>([])
  const [total, setTotal] = useState(0)
  const [tick, setTick] = useState(0)
  const [adding, setAdding] = useState(false)
  const [saving, setSaving] = useState(false)
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let active = true
    setLoading(true)
    chemicalApi.list(page).then(({ data }) => {
      if (active) { setRows(data.items); setTotal(data.total) }
    }).catch(showError).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [page, tick])
  const material = rows.find(row => row.id === selected)
  async function create(values: ChemicalMaterialInput) {
    setSaving(true)
    try {
      await chemicalApi.create(values)
      setAdding(false)
      setPage(1)
      setTick(t => t + 1)
    } catch (error) { showError(error) }
    finally { setSaving(false) }
  }
  return <>
    <Typography.Title level={3}>化学品台账与作业核查</Typography.Title>
    {canCreate && <Button type="primary" onClick={() => setAdding(true)} style={{ marginBottom: 16 }}>登记物料</Button>}
    <Table rowKey="id" dataSource={rows} loading={loading} scroll={{ x: 630 }}
      pagination={{ current: page, pageSize: 20, total, onChange: setPage, showSizeChanger: false }} columns={[
        { title: '编号', dataIndex: 'code' }, { title: '物料', dataIndex: 'name' }, { title: '存放位置', dataIndex: 'location' },
        { title: '责任班组', dataIndex: 'custodian' }, { title: '库存（件）', dataIndex: 'balance' },
        { title: '操作', render: (_, row) => <Button type="link" onClick={() => setSelected(row.id)}>查看台账</Button> },
      ]} />
    {material && <MaterialDetail key={material.id} material={material} refresh={() => setTick(t => t + 1)} close={() => setSelected(undefined)} />}
    <Modal open={adding} title="登记物料" footer={null} destroyOnClose onCancel={() => setAdding(false)}>
      <Form layout="vertical" onFinish={create}>{fields.map(([name, label, maxLength]) =>
        <Form.Item key={name} name={name} label={label} rules={required}><Input maxLength={maxLength} /></Form.Item>)}
        <Button type="primary" htmlType="submit" loading={saving}>保存物料</Button>
      </Form>
    </Modal>
  </>
}
