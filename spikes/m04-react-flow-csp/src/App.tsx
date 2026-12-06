import { useCallback } from 'react'
import {
  Background,
  Controls,
  ReactFlow,
  addEdge,
  useEdgesState,
  useNodesState,
  type Connection,
  type EdgeTypes,
  type Node,
} from '@xyflow/react'
import { LabelledEdge, type LabelledEdgeType } from './LabelledEdge.tsx'
import { nextId } from './ids.ts'

const initialNodes: Node[] = [
  { id: 'n1', position: { x: 0, y: 0 }, data: { label: 'Client' } },
  { id: 'n2', position: { x: 0, y: 200 }, data: { label: 'API' } },
]

const edgeTypes: EdgeTypes = { labelled: LabelledEdge }

export default function App() {
  const [nodes, setNodes, onNodesChange] = useNodesState(initialNodes)
  const [edges, setEdges, onEdgesChange] = useEdgesState<LabelledEdgeType>([])

  const addNode = useCallback(() => {
    setNodes((current) => {
      const id = nextId('n', current)
      return [
        ...current,
        { id, position: { x: 250, y: 100 }, data: { label: `Node ${id}` } },
      ]
    })
  }, [setNodes])

  const onConnect = useCallback(
    (connection: Connection) => {
      setEdges((current) => {
        const edge: LabelledEdgeType = {
          ...connection,
          id: nextId('e', current),
          type: 'labelled',
          data: { label: 'calls' },
        }
        return addEdge(edge, current)
      })
    },
    [setEdges],
  )

  return (
    <div className="app">
      <div className="toolbar">
        <button type="button" onClick={addNode}>
          Add node
        </button>
      </div>
      <div className="canvas">
        <ReactFlow<Node, LabelledEdgeType>
          nodes={nodes}
          edges={edges}
          edgeTypes={edgeTypes}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          deleteKeyCode={['Backspace', 'Delete']}
          fitView
        >
          <Background />
          <Controls />
        </ReactFlow>
      </div>
    </div>
  )
}
