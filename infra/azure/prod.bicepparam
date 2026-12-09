using './main.bicep'

param env = 'prod'
param deployApp = true
param imageTag = '1.0.0'      // pin a tag in prod; never deploy :latest
param maxReplicas = 1         // raise only with sessions.backend=redis
param mentorModels = '["claude-sonnet-5-5","gpt-5-mini"]'
param guardModels = '["claude-haiku-5-5","gpt-5-mini"]'
param judgeModels = '["claude-sonnet-5-5","gpt-5-mini"]'
