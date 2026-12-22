import { test } from 'node:test'
import assert from 'node:assert/strict'
import { defaultScope, defaultCalls, defaultAnalytics, changeScope, validCorrelation, nextSort, previousOffset, PAGE_SIZE } from './activity/model.ts'
test('scoped defaults, fixed identity and historical selection', () => {
  const tag='a'.repeat(32)
  const fixed={tool_id:'historical/read',task_id:tag}
  const scope=defaultScope(fixed)
  assert.equal(scope.hours,720)
  assert.equal(scope.source_id,'historical')
  assert.equal(defaultCalls(fixed).correlation_id,tag)
  assert.deepEqual(changeScope(scope,{source_id:'other',tool_id:''},fixed),scope)
  assert.equal(changeScope(scope,{source_id:'other'}).tool_id,'')
  assert.equal(validCorrelation(tag),true)
  assert.equal(validCorrelation(tag.toUpperCase()),false)
})
test('sort directions and bounded previous paging', () => {
  const selected={...defaultAnalytics,offset:50}
  assert.deepEqual(nextSort(selected,'observed_calls'),{...selected,direction:'asc',offset:0})
  assert.deepEqual(nextSort(selected,'error_rate'),{...selected,sort:'error_rate',direction:'desc',offset:0})
  assert.equal(previousOffset(PAGE_SIZE),0)
  assert.equal(previousOffset(0),0)
})
