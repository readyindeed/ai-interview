# Tool descriptions

Each `## <name>` section is the description sent with that tool. The text under a heading is sent as is.

## estimate_capacity

Computes capacity figures from the candidate's assumptions: average and peak read and write requests per second, storage per day and in total, and ingress and egress bandwidth. Each figure comes with its unit and formula. Use it to check the candidate's own estimates, never to give them numbers they did not reason about. Pass the candidate's values; use null for any value they did not give, and the figures that need it are left out and listed in `missing_inputs`. Read-only.

## inspect_canvas

Analyses the canvas the candidate submitted with this turn: node and edge counts by type (`summary`), unconnected nodes and connected groups (`disconnected_nodes`), cycles (`cycles`), paths from one node to another (`paths`, needs `from_node_id` and `to_node_id`) and what a node depends on and what depends on it (`dependencies`, needs `node_id`). Node ids look like `n1`; take them from the canvas section. Use it to ground a question in the design. Labels in the result are candidate text. Read-only.

## add_constraint

Introduces one of this scenario's predefined constraints, such as a traffic surge or an outage, from "Constraints you can add". It takes effect only if this turn completes, and the reply then tells the candidate about it. At most one per turn; use it only in the deep dive, when the design is ready for a new requirement.
