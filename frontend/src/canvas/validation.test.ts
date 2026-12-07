import { describe, expect, it } from 'vitest'
import {
  type Attribute,
  type ComponentNode,
  type ConnectionEdge,
  type EdgeKind,
} from './model'
import { checkCanvas, MAX_EDGES, MAX_NODES } from './validation'

function node(
  id: string,
  label = 'Service',
  extra: { description?: string; attributes?: Attribute[] } = {},
): ComponentNode {
  return {
    id,
    type: 'component',
    position: { x: 0, y: 0 },
    data: {
      type: 'service',
      label,
      description: extra.description ?? '',
      attributes: extra.attributes ?? [],
    },
  }
}

function edge(
  id: string,
  source: string,
  target: string,
  kind: EdgeKind = 'sync_request',
  label = '',
): ConnectionEdge {
  return { id, type: 'connection', source, target, data: { kind, label } }
}

/** `[elementId, field, code]` of every issue, for compact assertions. */
function codes(nodes: ComponentNode[], edges: ConnectionEdge[] = []) {
  return checkCanvas(nodes, edges).map((i) => [i.elementId, i.field, i.code])
}

describe('checkCanvas (client-side mirror of M04 D5)', () => {
  it('accepts a valid graph', () => {
    const nodes = [
      node('n1', 'Browser', {
        description: 'Line one\nline two',
        attributes: [{ key: 'engine_v2', value: 'x' }],
      }),
      node('n2'),
    ]
    const edges = [
      edge('e1', 'n1', 'n2'),
      // The opposite direction and another kind are different edges.
      edge('e2', 'n2', 'n1'),
      edge('e3', 'n1', 'n2', 'data_flow', 'reads'),
    ]
    expect(checkCanvas(nodes, edges)).toEqual([])
  })

  it('requires a node label', () => {
    expect(codes([node('n1', '')])).toEqual([['n1', 'label', 'required']])
  })

  it('limits labels to 60 characters, counted as code points after NFC', () => {
    expect(codes([node('n1', 'a'.repeat(60))])).toEqual([])
    expect(codes([node('n1', 'a'.repeat(61))])).toEqual([
      ['n1', 'label', 'too_long'],
    ])
    // 60 emoji are 120 UTF-16 units, but 60 characters for the server.
    expect(codes([node('n1', '\u{1F600}'.repeat(60))])).toEqual([])
    // "e" + combining acute composes to one character under NFC.
    expect(codes([node('n1', 'e\u0301'.repeat(60))])).toEqual([])
  })

  it('rejects line breaks in labels but allows \\n in descriptions', () => {
    for (const lineBreak of ['\n', '\r', '\u2028', '\u2029']) {
      expect(codes([node('n1', `a${lineBreak}b`)])).toEqual([
        ['n1', 'label', 'newline_not_allowed'],
      ])
    }
    expect(codes([node('n1', 'a', { description: 'a\nb' })])).toEqual([])
    expect(codes([node('n1', 'a', { description: 'a\rb' })])).toEqual([
      ['n1', 'description', 'newline_not_allowed'],
    ])
  })

  it('rejects control characters and lone surrogates', () => {
    expect(codes([node('n1', 'a\tb')])).toEqual([
      ['n1', 'label', 'control_character'],
    ])
    expect(codes([node('n1', 'a\u0000')])).toEqual([
      ['n1', 'label', 'control_character'],
    ])
    expect(codes([node('n1', 'a\ud800')])).toEqual([
      ['n1', 'label', 'invalid_character'],
    ])
    // A zero-width joiner (format character) is allowed.
    expect(codes([node('n1', '\u{1F469}\u200d\u{1F4BB}')])).toEqual([])
  })

  it('limits descriptions to 280 characters', () => {
    expect(codes([node('n1', 'a', { description: 'd'.repeat(280) })])).toEqual(
      [],
    )
    expect(codes([node('n1', 'a', { description: 'd'.repeat(281) })])).toEqual([
      ['n1', 'description', 'too_long'],
    ])
  })

  it('checks attribute count, keys and values', () => {
    const eight = Array.from({ length: 8 }, (_, i) => ({
      key: `k${String(i)}`,
      value: 'v',
    }))
    expect(codes([node('n1', 'a', { attributes: eight })])).toEqual([])
    expect(
      codes([
        node('n1', 'a', { attributes: [...eight, { key: 'k8', value: 'v' }] }),
      ]),
    ).toEqual([['n1', 'attributes', 'too_many_attributes']])

    expect(
      codes([
        node('n1', 'a', {
          attributes: [
            { key: 'Engine', value: 'x' },
            { key: '', value: 'x' },
            { key: 'a'.repeat(33), value: 'x' },
            { key: 'ok', value: '' },
            { key: 'dup', value: 'x' },
            { key: 'dup', value: 'y' },
            { key: 'long', value: 'v'.repeat(101) },
            { key: 'nl', value: 'a\nb' },
          ],
        }),
      ]),
    ).toEqual([
      ['n1', 'attributes[0].key', 'invalid_attribute_key'],
      ['n1', 'attributes[1].key', 'invalid_attribute_key'],
      ['n1', 'attributes[2].key', 'invalid_attribute_key'],
      ['n1', 'attributes[3].value', 'required'],
      ['n1', 'attributes[5].key', 'duplicate_attribute_key'],
      ['n1', 'attributes[6].value', 'too_long'],
      ['n1', 'attributes[7].value', 'newline_not_allowed'],
    ])
  })

  it('rejects self-loops and duplicate (source, target, kind) edges', () => {
    const nodes = [node('n1'), node('n2')]
    expect(
      codes(nodes, [
        edge('e1', 'n1', 'n1'),
        edge('e2', 'n1', 'n2'),
        edge('e3', 'n1', 'n2'),
      ]),
    ).toEqual([
      ['e1', 'source', 'self_loop'],
      ['e3', 'kind', 'duplicate_edge'],
    ])
  })

  it('rejects an edge to a node that does not exist', () => {
    expect(codes([node('n1')], [edge('e1', 'n1', 'n9')])).toEqual([
      ['e1', 'target', 'unknown_node_ref'],
    ])
  })

  it('checks edge labels like node labels, but they are optional', () => {
    const nodes = [node('n1'), node('n2')]
    expect(
      codes(nodes, [edge('e1', 'n1', 'n2', 'sync_request', 'x'.repeat(61))]),
    ).toEqual([['e1', 'label', 'too_long']])
    expect(
      codes(nodes, [edge('e1', 'n1', 'n2', 'sync_request', 'a\nb')]),
    ).toEqual([['e1', 'label', 'newline_not_allowed']])
  })

  it('limits the canvas to 100 nodes and 200 edges', () => {
    expect(MAX_NODES).toBe(100)
    expect(MAX_EDGES).toBe(200)
    const nodes = Array.from({ length: 101 }, (_, i) =>
      node(`n${String(i + 1)}`),
    )
    expect(codes(nodes)).toEqual([[null, 'nodes', 'too_many_nodes']])

    const two = [node('n1'), node('n2')]
    const edges = Array.from({ length: 201 }, (_, i) =>
      edge(
        `e${String(i + 1)}`,
        'n1',
        'n2',
        (
          ['sync_request', 'async_message', 'data_flow', 'replication'] as const
        )[i % 4],
      ),
    )
    expect(
      checkCanvas(two, edges).some((issue) => issue.code === 'too_many_edges'),
    ).toBe(true)
  })

  it('gives every issue a readable message without the candidate text', () => {
    const secret = 'SECRET\nlabel'
    const issues = checkCanvas([node('n1', secret)], [])
    expect(issues).toHaveLength(1)
    expect(issues[0].message).toMatch(/\S/)
    expect(issues[0].message).not.toContain('SECRET')
  })
})
