// Azure Durable Task Scheduler (DTS): durable execution for multi-step workflows.
//
// The orchestrator and activities run in the API Container App, not in
// Azure Functions. The worker shares the API image, network and identity.
// The task hub isolates workflow runs; grant the worker access to that
// hub rather than to every hub on the scheduler.
//
// The root template provisions the paid scheduler and task hub only
// when enableDurableWorkflows is true. Check the selected parameters:
//
//   main.bicep           defaults to false
//   main.parameters.json defaults to true
//
// Durable runs use the same shared apps gateway as interactive calls. DTS
// carries orchestration state only; it is not in the model path.
@description('Region for the workflow scheduler.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Workload identifier used in resource names.')
param workload string

@description('Environment name used in resource names.')
param environmentName string

@description('Stable suffix for globally unique resource names.')
param uniqueSuffix string

@description('Name of the hub that isolates this environment\'s workflow runs.')
param taskHubName string = 'ai4ia'

@description('Object IDs to grant Durable Task Data Contributor on this hub only.')
param dataContributorPrincipalIds array = []

@description('Scheduler tier: Consumption for usage billing or Dedicated for reserved capacity.')
@allowed([
  'Consumption'
  'Dedicated'
])
param skuName string = 'Consumption'

@description('Dedicated scheduler capacity. Ignored for Consumption.')
param skuCapacity int = 1

@description('Allowed scheduler client IP ranges. The default accepts all IPv4 addresses; Entra authentication and hub access still apply.')
param ipAllowlist array = [
  '0.0.0.0/0'
]

// Durable Task Data Contributor. Read/write orchestration instances: schedule,
// query, terminate, purge. This is the role the API needs for both the client
// (schedule/get_status) and the worker (dequeue/complete work items).
// https://learn.microsoft.com/azure/role-based-access-control/built-in-roles/integration#durable-task-data-contributor
var durableTaskDataContributorRoleId = '0ad04412-c4d5-4796-b79c-f76d14c8d402'

resource scheduler 'Microsoft.DurableTask/schedulers@2026-02-01' = {
  // Pattern is ^[a-zA-Z0-9-]{3,64}$ -- alphanumeric and hyphen only, so no
  // underscores or dots may be introduced into the tokens that build this.
  name: take('dts-${workload}-${environmentName}-${uniqueSuffix}', 64)
  location: location
  tags: tags
  properties: {
    ipAllowlist: ipAllowlist
    // capacity is only meaningful for Dedicated (fixed monthly cost per Capacity
    // Unit, and it drives zone redundancy). Consumption bills per action
    // dispatched, so capacity has nothing to scale. Omitted there rather than
    // sent-and-hoped: this resource is provisioned only behind an operator flag,
    // so a first deploy that the RP rejects would surface as a failed change
    // window, not as something CI could have caught.
    sku: skuName == 'Dedicated'
      ? {
          name: skuName
          capacity: skuCapacity
        }
      : {
          name: skuName
        }
  }
}

resource taskHub 'Microsoft.DurableTask/schedulers/taskHubs@2026-02-01' = {
  parent: scheduler
  name: taskHubName
}

// Scoped to the TASK HUB, not the scheduler: a future second app sharing this
// scheduler gets its own hub and cannot read this one's orchestration payloads
// (which carry user prompts and model output).
resource dataContributorAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for pid in dataContributorPrincipalIds: {
  name: guid(taskHub.id, pid, durableTaskDataContributorRoleId)
  scope: taskHub
  properties: {
    principalId: pid
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', durableTaskDataContributorRoleId)
    principalType: 'ServicePrincipal'
  }
}]

@description('Name of the deployed Durable Task Scheduler.')
output schedulerName string = scheduler.name

@description('Data endpoint reported by the scheduler.')
output endpoint string = scheduler.properties.endpoint

@description('Hub name supplied to the API as AI4IA_DURABLE_TASK_HUB_NAME.')
output taskHubName string = taskHub.name
