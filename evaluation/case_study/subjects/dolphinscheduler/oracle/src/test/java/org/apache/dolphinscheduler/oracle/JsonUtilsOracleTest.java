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
import org.apache.dolphinscheduler.common.enums.CommandType;
import org.apache.dolphinscheduler.common.enums.DataType;
import org.apache.dolphinscheduler.common.enums.Direct;
import org.apache.dolphinscheduler.common.enums.TaskTimeoutStrategy;
import org.apache.dolphinscheduler.common.model.TaskNode;
import org.apache.dolphinscheduler.common.process.Property;
import org.apache.dolphinscheduler.common.task.TaskTimeoutParameter;
import org.apache.dolphinscheduler.common.utils.JSONUtils;
import org.apache.dolphinscheduler.common.utils.ParameterUtils;
import org.junit.Assert;
import org.junit.Test;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Behaviour of the project's JSON helpers that a JSON-library swap must keep.
 * Results typed by the JSON library are held as Object and compared as JSON text,
 * so the test compiles against any library.
 */
public class JsonUtilsOracleTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private static JsonNode tree(Object json) throws Exception {
        return MAPPER.readTree(String.valueOf(json));
    }

    @Test
    public void parseObjectWithClassReadsEveryField() {
        Property property = JSONUtils.parseObject(
                "{\"prop\":\"day\",\"direct\":\"IN\",\"type\":\"VARCHAR\",\"value\":\"2020-05-31\"}", Property.class);
        Assert.assertEquals("day", property.getProp());
        Assert.assertEquals(Direct.IN, property.getDirect());
        Assert.assertEquals(DataType.VARCHAR, property.getType());
        Assert.assertEquals("2020-05-31", property.getValue());
    }

    @Test
    public void parseObjectWithClassReturnsNullForEmptyOrBrokenInput() {
        Assert.assertNull(JSONUtils.parseObject("", Property.class));
        Assert.assertNull(JSONUtils.parseObject("{not json", Property.class));
    }

    @Test
    public void toListReadsEveryElement() {
        List<Property> list = JSONUtils.toList(
                "[{\"prop\":\"a\",\"value\":\"1\"},{\"prop\":\"b\",\"value\":\"2\"}]", Property.class);
        Assert.assertEquals(2, list.size());
        Assert.assertEquals("a", list.get(0).getProp());
        Assert.assertEquals("2", list.get(1).getValue());
        Assert.assertTrue(JSONUtils.toList("", Property.class).isEmpty());
        Assert.assertTrue(JSONUtils.toList("[{broken", Property.class).isEmpty());
    }

    @Test
    public void toMapReadsStringValues() {
        Map<String, String> map = JSONUtils.toMap("{\"user\":\"root\",\"password\":\"secret\"}");
        Assert.assertEquals(2, map.size());
        Assert.assertEquals("root", map.get("user"));
        Assert.assertEquals("secret", map.get("password"));
        Assert.assertNull(JSONUtils.toMap(""));
        Assert.assertNull(JSONUtils.toMap("{broken"));
    }

    @Test
    public void toMapWithTypesReadsEveryEntry() {
        Map<String, Object> map = JSONUtils.toMap("{\"a\":\"x\",\"b\":\"y\"}", String.class, Object.class);
        Assert.assertEquals(2, map.size());
        Assert.assertEquals("x", String.valueOf(map.get("a")));
        Assert.assertEquals("y", String.valueOf(map.get("b")));
        Assert.assertNull(JSONUtils.toMap("", String.class, Object.class));
        Assert.assertNull(JSONUtils.toMap("{broken", String.class, Object.class));
    }

    @Test
    public void toJsonStringWritesBeanFields() throws Exception {
        JsonNode json = tree(JSONUtils.toJsonString(new Property("day", Direct.OUT, DataType.INTEGER, "7")));
        Assert.assertEquals("day", json.get("prop").asText());
        Assert.assertEquals("OUT", json.get("direct").asText());
        Assert.assertEquals("INTEGER", json.get("type").asText());
        Assert.assertEquals("7", json.get("value").asText());
    }

    @Test
    public void toJsonStringWritesMaps() throws Exception {
        Map<String, Object> map = new HashMap<>();
        map.put("n", 3);
        map.put("s", "x");
        JsonNode json = tree(JSONUtils.toJsonString(map));
        Assert.assertEquals(3, json.get("n").asInt());
        Assert.assertEquals("x", json.get("s").asText());
    }

    @Test
    public void parseObjectWithoutClassKeepsTheStructure() throws Exception {
        String input = "{\"tasks\":[{\"type\":\"SHELL\",\"params\":{\"rawScript\":\"echo 1\"}}],\"timeout\":0}";
        Object parsed = JSONUtils.parseObject(input);
        Assert.assertEquals(tree(input), tree(parsed));
    }

    @Test(expected = RuntimeException.class)
    public void parseObjectWithoutClassRejectsBrokenInput() {
        JSONUtils.parseObject("{broken");
    }

    @Test
    public void parseArrayKeepsTheStructure() throws Exception {
        String input = "[{\"a\":1},{\"b\":[true,null,\"s\"]}]";
        Object parsed = JSONUtils.parseArray(input);
        Assert.assertEquals(tree(input), tree(parsed));
    }

    @Test(expected = RuntimeException.class)
    public void parseArrayRejectsBrokenInput() {
        JSONUtils.parseArray("[broken");
    }

    @Test
    public void curingGlobalParamsResolvesPlaceholdersAndWritesTheList() throws Exception {
        Map<String, String> globalParamMap = new HashMap<>();
        globalParamMap.put("name", "dolphin");
        globalParamMap.put("greeting", "${name}");
        List<Property> globalParamList = new ArrayList<>();
        globalParamList.add(new Property("name", Direct.IN, DataType.VARCHAR, "${name}"));
        globalParamList.add(new Property("greeting", Direct.IN, DataType.VARCHAR, "${greeting}"));

        String result = ParameterUtils.curingGlobalParams(globalParamMap, globalParamList, CommandType.START_PROCESS, null);

        JsonNode json = tree(result);
        Assert.assertTrue(json.isArray());
        Assert.assertEquals(2, json.size());
        Assert.assertEquals("name", json.get(0).get("prop").asText());
        Assert.assertEquals("dolphin", json.get(0).get("value").asText());
        Assert.assertEquals("greeting", json.get(1).get("prop").asText());
        Assert.assertEquals("dolphin", json.get(1).get("value").asText());
        Assert.assertEquals("IN", json.get(1).get("direct").asText());
    }

    @Test
    public void taskTimeoutParameterIsReadFromTheTimeoutJson() {
        TaskNode taskNode = new TaskNode();
        taskNode.setTimeout("{\"enable\":true,\"strategy\":\"WARN,FAILED\",\"interval\":30}");
        TaskTimeoutParameter parameter = taskNode.getTaskTimeoutParameter();
        Assert.assertTrue(parameter.getEnable());
        Assert.assertEquals(TaskTimeoutStrategy.WARNFAILED, parameter.getStrategy());
        Assert.assertEquals(30, parameter.getInterval());

        taskNode.setTimeout("{\"enable\":false,\"strategy\":\"FAILED\",\"interval\":5}");
        parameter = taskNode.getTaskTimeoutParameter();
        Assert.assertFalse(parameter.getEnable());
        Assert.assertEquals(TaskTimeoutStrategy.FAILED, parameter.getStrategy());
        Assert.assertEquals(5, parameter.getInterval());
    }
}
