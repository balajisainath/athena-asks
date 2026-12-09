using './main.bicep'

param env = 'dev'
param deployApp = false   // set true after the first image push
param imageTag = 'latest'
param maxReplicas = 1
// Cheaper chain for dev; keys for these providers must exist in nm-kv-dev.
param mentorModels = '["claude-haiku-5-5","gpt-5-mini"]'
param guardModels = '["claude-haiku-5-5","gpt-5-mini"]'
param judgeModels = '["claude-haiku-5-5","gpt-5-mini"]'
