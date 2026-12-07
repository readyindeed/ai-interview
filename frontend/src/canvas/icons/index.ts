import type { ComponentType } from 'react'
import type { NodeType } from '../model'
import {
  ApiGatewayIcon,
  CacheIcon,
  CdnIcon,
  ClientIcon,
  DatabaseIcon,
  ExternalServiceIcon,
  LoadBalancerIcon,
  MessageQueueIcon,
  ObjectStorageIcon,
  OtherIcon,
  SearchIndexIcon,
  ServiceIcon,
  WorkerIcon,
} from './NodeIcons'

/** One local SVG icon per D4 node type. */
export const NODE_ICONS: Record<NodeType, ComponentType> = {
  client: ClientIcon,
  cdn: CdnIcon,
  load_balancer: LoadBalancerIcon,
  api_gateway: ApiGatewayIcon,
  service: ServiceIcon,
  worker: WorkerIcon,
  cache: CacheIcon,
  database: DatabaseIcon,
  object_storage: ObjectStorageIcon,
  message_queue: MessageQueueIcon,
  search_index: SearchIndexIcon,
  external_service: ExternalServiceIcon,
  other: OtherIcon,
}
