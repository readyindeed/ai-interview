import { NODE_ICONS } from './icons'
import { NODE_TYPE_LABELS, NODE_TYPES, type NodeType } from './model'

interface Props {
  /** False at the node limit (D5), so no button adds an invalid node. */
  canAdd: boolean
  onAdd: (type: NodeType) => void
}

/** One button per D4 node type. The editor decides where the node goes. */
export default function Palette({ canAdd, onAdd }: Props) {
  return (
    <div className="palette" role="group" aria-label="Add component">
      {NODE_TYPES.map((type) => {
        const NodeIcon = NODE_ICONS[type]
        return (
          <button
            key={type}
            type="button"
            disabled={!canAdd}
            onClick={() => {
              onAdd(type)
            }}
          >
            <NodeIcon />
            <span>{NODE_TYPE_LABELS[type]}</span>
          </button>
        )
      })}
    </div>
  )
}
