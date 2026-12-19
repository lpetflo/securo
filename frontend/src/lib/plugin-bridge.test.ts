import { describe, expect, it } from 'vitest'

import {
  MAX_FRAME_HEIGHT,
  MIN_FRAME_HEIGHT,
  buildPageSrcdoc,
  findPageAction,
  parsePluginMessage,
} from './plugin-bridge'

describe('plugin bridge protocol', () => {
  it('parses the messages a page may send', () => {
    expect(parsePluginMessage({ source: 'securo-plugin', type: 'hello', sdkMajor: 1 })).toEqual({
      type: 'hello',
      sdkMajor: 1,
    })
    expect(
      parsePluginMessage({ source: 'securo-plugin', type: 'request', id: 'r1', method: 'store.list', params: { collection: 'notes' } }),
    ).toEqual({ type: 'request', id: 'r1', method: 'store.list', params: { collection: 'notes' } })
    expect(parsePluginMessage({ source: 'securo-plugin', type: 'toast', message: 'Saved', kind: 'success' })).toEqual({
      type: 'toast',
      message: 'Saved',
      kind: 'success',
    })
    expect(parsePluginMessage({ source: 'securo-plugin', type: 'resize', height: 5000 })).toEqual({
      type: 'resize',
      height: 5000,
    })
    expect(parsePluginMessage({ source: 'securo-plugin', type: 'resize', height: 1_000_000 })).toEqual({
      type: 'resize',
      height: MAX_FRAME_HEIGHT,
    })
    expect(parsePluginMessage({ source: 'securo-plugin', type: 'resize', height: 1 })).toEqual({
      type: 'resize',
      height: MIN_FRAME_HEIGHT,
    })
  })

  it('ignores messages from other sources and malformed ones', () => {
    for (const bad of [
      null,
      'hello',
      [],
      { source: 'other', type: 'hello', sdkMajor: 1 },
      { source: 'securo-plugin', type: 'hello', sdkMajor: '1' },
      { source: 'securo-plugin', type: 'request', id: '', method: 'store.list' },
      { source: 'securo-plugin', type: 'request', id: 'r1', method: 'store.list', params: [] },
      { source: 'securo-plugin', type: 'resize', height: Number.NaN },
      { source: 'securo-plugin', type: 'unknown' },
    ]) {
      expect(parsePluginMessage(bad)).toBeNull()
    }
  })

  it('builds a frame document that only allows the bundle by hash', () => {
    const html = buildPageSrcdoc({ js: 'console.log(1)', css: 'body{}', script_sha256: 'AAA=', style_sha256: 'BBB=' })
    expect(html).toContain("default-src 'none'")
    expect(html).toContain("script-src 'sha256-AAA='")
    expect(html).toContain("style-src 'sha256-BBB='")
    expect(html).toContain("connect-src 'none'")
    expect(html).toContain('<style>body{}</style>')
    expect(html).toContain('<script>console.log(1)</script>')
    expect(html.indexOf('Content-Security-Policy')).toBeLessThan(html.indexOf('<style>'))

    const withoutCss = buildPageSrcdoc({ js: 'x()', css: null, script_sha256: 'AAA=', style_sha256: null })
    expect(withoutCss).toContain("style-src 'none'")
    expect(withoutCss).not.toContain('<style>')
  })

  it('only finds actions the manifest declares', () => {
    const actions = [
      { key: 'ping', name: null, description: null, writes: false },
      { key: 'save', name: null, description: null, writes: true },
    ]
    expect(findPageAction({ actions }, 'save')?.writes).toBe(true)
    expect(findPageAction({ actions }, 'nope')).toBeNull()
    expect(findPageAction({ actions }, 3)).toBeNull()
  })
})
