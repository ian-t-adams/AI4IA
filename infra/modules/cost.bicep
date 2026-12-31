// Cost guardrail: a resource-group-scoped consumption budget with optional alerts.
@description('Name of the resource group budget.')
param name string

@description('Monthly alert budget in billing currency, not a spending cap.')
param amount int = 1000

@description('First day of a month (yyyy-MM-dd). Defaults to this month; keep the original date for an existing budget.')
param startDate string = utcNow('yyyy-MM-01')

@description('Recipients for budget notifications. Leave empty to track costs without email.')
param alertEmails array = []

@description('Percentages of the budget that trigger notifications.')
param thresholds array = [
  50
  80
  100
]

// Build a notification per (threshold) only when at least one email is supplied.
var notifications = empty(alertEmails) ? {} : toObject(thresholds, t => 'pct_${t}', t => {
  enabled: true
  operator: 'GreaterThanOrEqualTo'
  threshold: t
  contactEmails: alertEmails
  thresholdType: 'Actual'
})

resource budget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: name
  properties: {
    category: 'Cost'
    amount: amount
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: startDate
    }
    notifications: notifications
  }
}

output budgetName string = budget.name
