import assert from "node:assert/strict";
import { test } from "node:test";
import { currentTurns } from "../web/v3.js";

test("只向相同接收方、模型和配置建议历史，兼容旧任务", () => {
  const turn = {task_id:"task", model:"old-model"};
  const task = {demo:false, recipient:"endpoint", scope:{}};
  const session = {active_task:"task", tasks:{task}, turns:[turn]};
  const matches = (model, id) => currentTurns(session,false,{},"endpoint",model,id);
  assert.deepEqual(matches("old-model"),[turn]);
  assert.deepEqual(matches("other-model"),[]);
  assert.deepEqual(matches("old-model","custom"),[]);
  task.profile_id = turn.profile_id = "custom";
  assert.deepEqual(matches("old-model","custom"),[turn]);
  assert.deepEqual(matches("old-model","similar"),[]);
  assert.deepEqual(matches("old-model"),[]);
  session.turns.push({task_id:"task", model:"new-model", profile_id:"custom"});
  assert.deepEqual(matches("new-model","custom"),[]);
  assert.deepEqual(matches("old-model","custom"),[]);
});
