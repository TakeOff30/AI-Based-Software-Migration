/*
 * Licensed to the Apache Software Foundation (ASF) under one or more
 * contributor license agreements.  See the NOTICE file distributed with
 * this work for additional information regarding copyright ownership.
 * The ASF licenses this file to You under the Apache License, Version 2.0
 * (the "License"); you may not use this file except in compliance with
 * the License.  You may obtain a copy of the License at
 *
 *    http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */
package org.apache.dolphinscheduler.oracle;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.dolphinscheduler.alert.template.impl.DefaultHTMLTemplate;
import org.apache.dolphinscheduler.alert.utils.DingTalkUtils;
import org.apache.dolphinscheduler.common.enums.CommandType;
import org.apache.dolphinscheduler.common.enums.DataType;
import org.apache.dolphinscheduler.common.enums.Direct;
import org.apache.dolphinscheduler.common.enums.ShowType;
import org.apache.dolphinscheduler.common.process.Property;
import org.apache.dolphinscheduler.dao.entity.Command;
import org.apache.dolphinscheduler.dao.entity.ProcessDefinition;
import org.apache.dolphinscheduler.dao.mapper.CommandMapper;
import org.apache.dolphinscheduler.dao.mapper.ProcessDefinitionMapper;
import org.apache.dolphinscheduler.remote.NettyRemotingClient;
import org.apache.dolphinscheduler.remote.command.log.RollViewLogRequestCommand;
import org.apache.dolphinscheduler.remote.utils.Host;
import org.apache.dolphinscheduler.service.log.LogClientService;
import org.apache.dolphinscheduler.service.process.ProcessService;
import org.junit.Assert;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.Mockito;
import org.mockito.junit.MockitoJUnitRunner;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Map;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.isNull;

/**
 * The JSON uses in the modules dolphinscheduler-api is built on: alert, dao, remote and service.
 * Removing the JSON library breaks their compilation too, so they belong to the migration.
 */
@RunWith(MockitoJUnitRunner.Silent.class)
public class DependencyModulesOracleTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    @InjectMocks
    private ProcessService processService;

    @Mock
    private CommandMapper commandMapper;

    @Mock
    private ProcessDefinitionMapper processDefineMapper;

    private static JsonNode tree(Object json) throws Exception {
        return MAPPER.readTree(String.valueOf(json));
    }

    @Test
    public void processDefinitionKeepsGlobalParamsTextListAndMapInStep() throws Exception {
        ProcessDefinition definition = new ProcessDefinition();
        definition.setGlobalParams("[{\"prop\":\"day\",\"direct\":\"IN\",\"type\":\"VARCHAR\",\"value\":\"$[yyyyMMdd]\"},"
                + "{\"prop\":\"owner\",\"direct\":\"IN\",\"type\":\"VARCHAR\",\"value\":\"dolphin\"}]");
        List<Property> list = definition.getGlobalParamList();
        Assert.assertEquals(2, list.size());
        Assert.assertEquals("day", list.get(0).getProp());
        Assert.assertEquals("$[yyyyMMdd]", list.get(0).getValue());
        Map<String, String> map = definition.getGlobalParamMap();
        Assert.assertEquals("dolphin", map.get("owner"));
        Assert.assertEquals("$[yyyyMMdd]", map.get("day"));

        ProcessDefinition other = new ProcessDefinition();
        other.setGlobalParamList(Collections.singletonList(new Property("n", Direct.OUT, DataType.INTEGER, "3")));
        JsonNode json = tree(other.getGlobalParams());
        Assert.assertTrue(json.isArray());
        Assert.assertEquals("n", json.get(0).get("prop").asText());
        Assert.assertEquals("OUT", json.get(0).get("direct").asText());
        Assert.assertEquals("INTEGER", json.get(0).get("type").asText());
        Assert.assertEquals("3", json.get(0).get("value").asText());
    }

    @Test
    public void recoverCommandIsNotDuplicatedForTheSameProcessInstance() {
        Command queued = new Command();
        queued.setCommandType(CommandType.REPEAT_RUNNING);
        queued.setCommandParam("{\"ProcessInstanceId\":42}");
        Command unrelated = new Command();
        unrelated.setCommandType(CommandType.START_PROCESS);
        unrelated.setCommandParam("{}");
        Mockito.when(commandMapper.selectList(isNull())).thenReturn(Arrays.asList(unrelated, queued));

        Command same = new Command();
        same.setCommandType(CommandType.RECOVER_SUSPENDED_PROCESS);
        same.setCommandParam("{\"ProcessInstanceId\":42}");
        Assert.assertFalse(processService.verifyIsNeedCreateCommand(same));

        Command different = new Command();
        different.setCommandType(CommandType.START_FAILURE_TASK_PROCESS);
        different.setCommandParam("{\"ProcessInstanceId\":43}");
        Assert.assertTrue(processService.verifyIsNeedCreateCommand(different));

        Command notRecovery = new Command();
        notRecovery.setCommandType(CommandType.START_PROCESS);
        notRecovery.setCommandParam("{\"ProcessInstanceId\":42}");
        Assert.assertTrue(processService.verifyIsNeedCreateCommand(notRecovery));
    }

    @Test
    public void subProcessIdsAreFoundRecursively() {
        ProcessDefinition parent = new ProcessDefinition();
        parent.setId(1);
        parent.setProcessDefinitionJson("{\"globalParams\":[],\"tasks\":[{\"type\":\"SUB_PROCESS\",\"id\":\"tasks-1\","
                + "\"name\":\"a\",\"params\":{\"processDefinitionId\":2},\"preTasks\":[]},{\"type\":\"SHELL\","
                + "\"id\":\"tasks-2\",\"name\":\"b\",\"params\":{\"rawScript\":\"echo\"},\"preTasks\":[]}],"
                + "\"tenantId\":-1,\"timeout\":0}");
        ProcessDefinition child = new ProcessDefinition();
        child.setId(2);
        child.setProcessDefinitionJson("{\"globalParams\":[],\"tasks\":[{\"type\":\"SUB_PROCESS\",\"id\":\"tasks-3\","
                + "\"name\":\"c\",\"params\":{\"processDefinitionId\":3},\"preTasks\":[]}],\"tenantId\":-1,\"timeout\":0}");
        ProcessDefinition leaf = new ProcessDefinition();
        leaf.setId(3);
        leaf.setProcessDefinitionJson("{\"globalParams\":[],\"tasks\":[{\"type\":\"SHELL\",\"id\":\"tasks-4\","
                + "\"name\":\"d\",\"params\":{\"rawScript\":\"echo\"},\"preTasks\":[]}],\"tenantId\":-1,\"timeout\":0}");
        Mockito.when(processDefineMapper.selectById(1)).thenReturn(parent);
        Mockito.when(processDefineMapper.selectById(2)).thenReturn(child);
        Mockito.when(processDefineMapper.selectById(3)).thenReturn(leaf);

        List<Integer> ids = new ArrayList<>();
        processService.recurseFindSubProcessId(1, ids);

        Assert.assertEquals(Arrays.asList(2, 3), ids);
    }

    @Test
    public void remoteCommandBodyIsTheRequestAsJson() throws Exception {
        org.apache.dolphinscheduler.remote.command.Command command =
                new RollViewLogRequestCommand("/logs/task.log", 10, 50).convert2Command();
        JsonNode body = tree(new String(command.getBody(), StandardCharsets.UTF_8));
        Assert.assertEquals("/logs/task.log", body.get("path").asText());
        Assert.assertEquals(10, body.get("skipLineNum").asInt());
        Assert.assertEquals(50, body.get("limit").asInt());
    }

    @Test
    public void logClientReadsTheLogFromTheResponseBody() throws Exception {
        LogClientService logClient = new LogClientService();
        NettyRemotingClient client = Mockito.mock(NettyRemotingClient.class);
        org.apache.dolphinscheduler.remote.command.Command response = new org.apache.dolphinscheduler.remote.command.Command();
        response.setBody("{\"msg\":\"line 1\\nline 2\"}".getBytes(StandardCharsets.UTF_8));
        Mockito.when(client.sendSync(any(Host.class), any(org.apache.dolphinscheduler.remote.command.Command.class), anyLong()))
                .thenReturn(response);
        Field field = LogClientService.class.getDeclaredField("client");
        field.setAccessible(true);
        Object original = field.get(logClient);
        field.set(logClient, client);
        try {
            Assert.assertEquals("line 1\nline 2", logClient.rollViewLog("127.0.0.1", 50051, "/logs/task.log", 0, 100));
        } finally {
            field.set(logClient, original);
            logClient.close();
        }
    }

    @Test
    public void tableAlertIsRenderedFromTheJsonRows() {
        String html = new DefaultHTMLTemplate().getMessageFromTemplate(
                "[{\"name\":\"job-1\",\"state\":\"FAILURE\"},{\"name\":\"job-2\",\"state\":\"SUCCESS\"}]",
                ShowType.TABLE, true);
        Assert.assertTrue(html, html.contains("job-1"));
        Assert.assertTrue(html, html.contains("FAILURE"));
        Assert.assertTrue(html, html.contains("job-2"));
        Assert.assertTrue(html, html.contains("state"));
    }

    @Test
    public void textAlertIsRenderedFromTheJsonList() {
        String html = new DefaultHTMLTemplate().getMessageFromTemplate("[\"first line\",\"second line\"]",
                ShowType.TEXT, true);
        Assert.assertTrue(html, html.contains("first line"));
        Assert.assertTrue(html, html.contains("second line"));
    }

    @Test
    public void dingTalkTextMessageIsJson() throws Exception {
        JsonNode json = tree(DingTalkUtils.textToJsonString("disk full #ds"));
        Assert.assertEquals("text", json.get("msgtype").asText());
        Assert.assertEquals("disk full #ds", json.get("text").get("content").asText());
    }

    /**
     * Two helpers nothing in this build calls any more. A migration may delete them; while they exist
     * they must still produce the same JSON.
     */
    @Test
    public void unusedJsonHelpersKeepTheirOutputWhileTheyExist() throws Exception {
        Object value = Collections.singletonMap("k", Arrays.asList(1, 2));
        String alertJson = invokeIfPresent("org.apache.dolphinscheduler.alert.utils.JSONUtils", "toJsonString", value);
        if (alertJson != null) {
            Assert.assertEquals(tree("{\"k\":[1,2]}"), tree(alertJson));
        }
        String remoteJson = invokeIfPresent("org.apache.dolphinscheduler.remote.utils.FastJsonSerializer",
                "serializeToString", value);
        if (remoteJson != null) {
            Assert.assertEquals(tree("{\"k\":[1,2]}"), tree(remoteJson));
        }
    }

    private static String invokeIfPresent(String className, String methodName, Object argument) throws Exception {
        Class<?> type;
        try {
            type = Class.forName(className);
        } catch (ClassNotFoundException e) {
            return null;
        }
        for (Method method : type.getMethods()) {
            if (method.getName().equals(methodName) && method.getParameterCount() == 1) {
                return (String) method.invoke(null, argument);
            }
        }
        return null;
    }
}
