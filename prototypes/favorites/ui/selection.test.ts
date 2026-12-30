import test from 'node:test'
import assert from 'node:assert/strict'
import { change, paint, paintTarget, intersect, range } from './src/selection.ts'

const shown = ['a','c','d','f','g']
const before = new Set(['b','d','g'])
function eq(actual: Set<string>, letters: string) {
  assert.deepEqual(actual, new Set(letters))
}
test('invert, all and clear leave filtered-out selections alone', () => {
  eq(change(before, shown, 'invert'), 'bacf')
  eq(change(before, shown, 'all'), 'bacdfg')
  eq(change(before, shown, 'clear'), 'b')
  eq(change(before, [], 'invert'), 'bdg')
  eq(before, 'bdg')
})
test('shift starts at anchor even when dragging upward, missing anchor is a single click', () => {
  assert.deepEqual(range(shown, 'f','a'), ['a','c','d','f'])
  assert.deepEqual(range(shown, 'b','g'), ['g'])
})
test('paint uses original snapshot on reversal, across gaps, in either direction', () => {
  eq(paint(before, shown, 'c','g'), 'bcdfg')
  eq(paint(before, shown, 'c','d'), 'bcdg')
  eq(paint(before, shown, 'c','a'), 'abcdg')
  eq(paint(before, shown, 'g','a'), 'b')
  eq(paint(before, shown, 'g','f'), 'bd')
  eq(before, 'bdg')
})
test('marquee intersects rows in scroll coordinates, including a reverse sweep', () => {
  const rows = shown.map((id,i) => ({id, top: 80*i, bottom: 80*(i+1)}))
  assert.deepEqual(intersect(rows, 320,130), ['c','d','f'])
  assert.deepEqual(intersect(rows, 130,320), ['c','d','f'])
})

test('a disabled gap does not extend a gesture into the next selectable row', () => {
  const rows = [{id:'a',top:0,bottom:100}, {id:'c',top:200,bottom:300}]
  assert.equal(paintTarget(rows,50,150), 'a')
  assert.equal(paintTarget(rows,250,150), 'c')
  assert.equal(paintTarget(rows,50,200), 'c')
  assert.equal(paintTarget(rows,250,99), 'a')
  assert.equal(paintTarget(rows,50,400), 'c')
})
