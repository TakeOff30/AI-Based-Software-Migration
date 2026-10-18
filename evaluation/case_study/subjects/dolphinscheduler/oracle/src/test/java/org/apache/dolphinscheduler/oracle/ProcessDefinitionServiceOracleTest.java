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
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.apache.dolphinscheduler.api.dto.treeview.TreeViewDto;
import org.apache.dolphinscheduler.api.enums.Status;
import org.apache.dolphinscheduler.api.service.ProcessDefinitionService;
import org.apache.dolphinscheduler.api.service.ProjectService;
import org.apache.dolphinscheduler.api.utils.exportprocess.DataSourceParam;
import org.apache.dolphinscheduler.api.utils.exportprocess.DependentParam;
import org.apache.dolphinscheduler.api.utils.exportprocess.ProcessAddTaskParam;
import org.apache.dolphinscheduler.api.utils.exportprocess.TaskNodeParamFactory;
import org.apache.dolphinscheduler.common.Constants;
import org.apache.dolphinscheduler.common.enums.ExecutionStatus;
import org.apache.dolphinscheduler.common.enums.FailureStrategy;
import org.apache.dolphinscheduler.common.enums.Priority;
import org.apache.dolphinscheduler.common.enums.UserType;
import org.apache.dolphinscheduler.common.enums.WarningType;
import org.apache.dolphinscheduler.dao.entity.DataSource;
import org.apache.dolphinscheduler.dao.entity.ProcessDefinition;
import org.apache.dolphinscheduler.dao.entity.ProcessInstance;
import org.apache.dolphinscheduler.dao.entity.Project;
import org.apache.dolphinscheduler.dao.entity.Schedule;
import org.apache.dolphinscheduler.dao.entity.TaskInstance;
import org.apache.dolphinscheduler.dao.entity.User;
import org.apache.dolphinscheduler.dao.mapper.DataSourceMapper;
import org.apache.dolphinscheduler.dao.mapper.ProcessDefinitionMapper;
import org.apache.dolphinscheduler.dao.mapper.ProcessInstanceMapper;
import org.apache.dolphinscheduler.dao.mapper.ProjectMapper;
import org.apache.dolphinscheduler.dao.mapper.ScheduleMapper;
import org.apache.dolphinscheduler.dao.mapper.TaskInstanceMapper;
import org.apache.dolphinscheduler.service.process.ProcessService;
import org.junit.After;
import org.junit.Assert;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.Mockito;
import org.mockito.junit.MockitoJUnitRunner;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.mock.web.MockMultipartFile;

import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;

/**
 * Export, import and tree view of process definitions: the paths that read and rewrite a
 * process definition's JSON (task params, data source names, dependencies, sub-processes).
 */
@RunWith(MockitoJUnitRunner.Silent.class)
public class ProcessDefinitionServiceOracleTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    @InjectMocks
    private ProcessDefinitionService processDefinitionService;

    @Mock
    private ProjectMapper projectMapper;

    @Mock
    private ProjectService projectService;

    @Mock
    private ProcessDefinitionMapper processDefineMapper;

    @Mock
    private ProcessInstanceMapper processInstanceMapper;

    @Mock
    private TaskInstanceMapper taskInstanceMapper;

    @Mock
    private ScheduleMapper scheduleMapper;

    @Mock
    private ProcessService processService;

    @Mock
    private DataSourceMapper dataSourceMapper;

    private final User loginUser = new User();

    private static final String[] HANDLED_TYPES = {"SQL", "PROCEDURE", "DEPENDENT"};
    private final Map<String, ProcessAddTaskParam> previousHandlers = new HashMap<>();

    /** The two task-param handlers are Spring beans in production; here they get the same mocks. */
    @Before
    public void registerTaskParamHandlers() throws Exception {
        for (String type : HANDLED_TYPES) {
            previousHandlers.put(type, TaskNodeParamFactory.getByTaskType(type));
        }
        DataSourceParam dataSourceParam = new DataSourceParam();
        set(dataSourceParam, "dataSourceMapper", dataSourceMapper);
        dataSourceParam.afterPropertiesSet();
        DependentParam dependentParam = new DependentParam();
        set(dependentParam, "processDefineMapper", processDefineMapper);
        set(dependentParam, "projectMapper", projectMapper);
        dependentParam.afterPropertiesSet();

        loginUser.setId(1);
        loginUser.setUserName("admin");
        loginUser.setUserType(UserType.ADMIN_USER);
        Map<String, Object> success = new HashMap<>();
        success.put(Constants.STATUS, Status.SUCCESS);
        Mockito.when(projectService.checkProjectAndAuth(any(), any(), anyString())).thenReturn(success);
    }

    /** The factory is static; other test classes in the same JVM must see their own handlers again. */
    @After
    @SuppressWarnings("unchecked")
    public void restoreTaskParamHandlers() throws Exception {
        Field field = TaskNodeParamFactory.class.getDeclaredField("taskServices");
        field.setAccessible(true);
        Map<String, ProcessAddTaskParam> handlers = (Map<String, ProcessAddTaskParam>) field.get(null);
        for (String type : HANDLED_TYPES) {
            ProcessAddTaskParam previous = previousHandlers.get(type);
            if (previous == null) {
                handlers.remove(type);
            } else {
                handlers.put(type, previous);
            }
        }
    }

    private static void set(Object target, String field, Object value) throws Exception {
        Field f = target.getClass().getDeclaredField(field);
        f.setAccessible(true);
        f.set(target, value);
    }

    private static JsonNode tree(Object json) throws Exception {
        return MAPPER.readTree(String.valueOf(json));
    }

    private static JsonNode task(JsonNode processJson, String name) {
        for (JsonNode task : processJson.get("tasks")) {
            if (name.equals(task.get("name").asText())) {
                return task;
            }
        }
        throw new AssertionError("no task " + name + " in " + processJson);
    }

    /** A params or dependence value may be stored as an object or as a JSON string. */
    private static JsonNode nested(JsonNode value) throws Exception {
        return value.isTextual() ? MAPPER.readTree(value.asText()) : value;
    }

    private static String exportableProcessJson() {
        return "{\"globalParams\":[],\"tasks\":["
                + "{\"type\":\"SQL\",\"id\":\"tasks-1\",\"name\":\"sql\",\"params\":{\"type\":\"MYSQL\",\"datasource\":1,"
                + "\"sql\":\"select 1\",\"sqlType\":\"0\",\"localParams\":[],\"udfs\":\"\",\"showType\":\"TABLE\","
                + "\"connParams\":\"\",\"preStatements\":[],\"postStatements\":[],\"title\":\"\",\"receivers\":\"\","
                + "\"receiversCc\":\"\"},\"description\":\"\",\"runFlag\":\"NORMAL\",\"dependence\":{},\"maxRetryTimes\":\"0\","
                + "\"retryInterval\":\"1\",\"timeout\":{\"strategy\":\"\",\"enable\":false},\"taskInstancePriority\":\"MEDIUM\","
                + "\"workerGroup\":\"default\",\"preTasks\":[]},"
                + "{\"type\":\"DEPENDENT\",\"id\":\"tasks-2\",\"name\":\"dep\",\"params\":{},\"description\":\"\","
                + "\"runFlag\":\"NORMAL\",\"dependence\":{\"relation\":\"AND\",\"dependTaskList\":[{\"relation\":\"AND\","
                + "\"dependItemList\":[{\"projectId\":2,\"definitionId\":46,\"depTasks\":\"ALL\",\"cycle\":\"day\","
                + "\"dateValue\":\"today\"}]}]},\"maxRetryTimes\":\"0\",\"retryInterval\":\"1\","
                + "\"timeout\":{\"strategy\":\"\",\"enable\":false},\"taskInstancePriority\":\"MEDIUM\","
                + "\"workerGroup\":\"default\",\"preTasks\":[]},"
                + "{\"type\":\"SHELL\",\"id\":\"tasks-3\",\"name\":\"shell\",\"params\":{\"resourceList\":[],"
                + "\"localParams\":[],\"rawScript\":\"echo 1\"},\"description\":\"\",\"runFlag\":\"NORMAL\","
                + "\"dependence\":{},\"maxRetryTimes\":\"0\",\"retryInterval\":\"1\","
                + "\"timeout\":{\"strategy\":\"\",\"enable\":false},\"taskInstancePriority\":\"MEDIUM\","
                + "\"workerGroup\":\"default\",\"preTasks\":[]}"
                + "],\"tenantId\":-1,\"timeout\":0}";
    }

    private void stubExportLookups() {
        DataSource dataSource = new DataSource();
        dataSource.setId(1);
        dataSource.setName("mysql-prod");
        Mockito.when(dataSourceMapper.selectById(1)).thenReturn(dataSource);
        ProcessDefinition upstream = new ProcessDefinition();
        upstream.setId(46);
        upstream.setName("upstream");
        upstream.setProjectName("projA");
        Mockito.when(processDefineMapper.queryByDefineId(46)).thenReturn(upstream);
    }

    @Test
    public void exportAddsDataSourceAndDependencyNamesAndKeepsTheRest() throws Exception {
        stubExportLookups();

        JsonNode exported = tree(processDefinitionService.addExportTaskNodeSpecialParam(exportableProcessJson()));

        JsonNode sqlParams = nested(task(exported, "sql").get("params"));
        Assert.assertEquals("mysql-prod", sqlParams.get("datasourceName").asText());
        Assert.assertEquals(1, sqlParams.get("datasource").asInt());
        Assert.assertEquals("select 1", sqlParams.get("sql").asText());
        JsonNode item = nested(task(exported, "dep").get("dependence"))
                .get("dependTaskList").get(0).get("dependItemList").get(0);
        Assert.assertEquals("projA", item.get("projectName").asText());
        Assert.assertEquals("upstream", item.get("definitionName").asText());
        Assert.assertEquals(46, item.get("definitionId").asInt());
        Assert.assertEquals("echo 1", nested(task(exported, "shell").get("params")).get("rawScript").asText());
        Assert.assertEquals(3, exported.get("tasks").size());
        Assert.assertEquals(-1, exported.get("tenantId").asInt());
    }

    @Test
    public void exportLeavesUnknownReferencesAlone() throws Exception {
        JsonNode exported = tree(processDefinitionService.addExportTaskNodeSpecialParam(exportableProcessJson()));

        Assert.assertFalse(nested(task(exported, "sql").get("params")).has("datasourceName"));
        JsonNode item = nested(task(exported, "dep").get("dependence"))
                .get("dependTaskList").get(0).get("dependItemList").get(0);
        Assert.assertFalse(item.has("definitionName"));
    }

    @Test
    public void batchExportWritesTheProcessMetadataFile() throws Exception {
        stubExportLookups();
        Project project = new Project();
        project.setId(2);
        project.setName("projA");
        Mockito.when(projectMapper.queryByName("projA")).thenReturn(project);
        ProcessDefinition definition = new ProcessDefinition();
        definition.setId(10);
        definition.setName("wf");
        definition.setProjectName("projA");
        definition.setProcessDefinitionJson(exportableProcessJson());
        definition.setLocations("{\"tasks-1\":{\"name\":\"sql\"}}");
        definition.setConnects("[]");
        Mockito.when(processDefineMapper.queryByDefineId(10)).thenReturn(definition);
        Schedule schedule = new Schedule();
        schedule.setWarningType(WarningType.FAILURE);
        schedule.setWarningGroupId(3);
        schedule.setStartTime(new Date(1590000000000L));
        schedule.setEndTime(new Date(1600000000000L));
        schedule.setCrontab("0 0 1 * * ? *");
        schedule.setFailureStrategy(FailureStrategy.CONTINUE);
        schedule.setProcessInstancePriority(Priority.HIGH);
        schedule.setWorkerGroup("default");
        Mockito.when(scheduleMapper.queryByProcessDefinitionId(10)).thenReturn(Collections.singletonList(schedule));

        MockHttpServletResponse response = new MockHttpServletResponse();
        processDefinitionService.batchExportProcessDefinitionByIds(loginUser, "projA", "10", response);

        JsonNode file = tree(response.getContentAsString());
        Assert.assertTrue(file.isArray());
        Assert.assertEquals(1, file.size());
        JsonNode meta = file.get(0);
        Assert.assertEquals("projA", meta.get("projectName").asText());
        Assert.assertEquals("wf", meta.get("processDefinitionName").asText());
        Assert.assertEquals("0 0 1 * * ? *", meta.get("scheduleCrontab").asText());
        Assert.assertEquals("FAILURE", meta.get("scheduleWarningType").asText());
        Assert.assertEquals(3, meta.get("scheduleWarningGroupId").asInt());
        Assert.assertEquals("CONTINUE", meta.get("scheduleFailureStrategy").asText());
        Assert.assertEquals("HIGH", meta.get("scheduleProcessInstancePriority").asText());
        Assert.assertEquals("default", meta.get("scheduleWorkerGroupName").asText());
        Assert.assertEquals("[]", meta.get("processDefinitionConnects").asText());
        JsonNode exportedJson = tree(meta.get("processDefinitionJson").asText());
        Assert.assertEquals("mysql-prod", nested(task(exportedJson, "sql").get("params")).get("datasourceName").asText());
    }

    private String importFile() throws Exception {
        ObjectNode process = (ObjectNode) MAPPER.readTree(exportableProcessJson());
        ArrayNode tasks = (ArrayNode) process.get("tasks");
        ObjectNode sqlParams = (ObjectNode) tasks.get(0).get("params");
        sqlParams.put("datasource", 99);
        sqlParams.put("datasourceName", "mysql-prod");
        ObjectNode item = (ObjectNode) tasks.get(1).get("dependence").get("dependTaskList").get(0)
                .get("dependItemList").get(0);
        item.put("projectId", 999);
        item.put("definitionId", 999);
        item.put("projectName", "projA");
        item.put("definitionName", "upstream");
        tasks.add(MAPPER.readTree("{\"type\":\"SUB_PROCESS\",\"id\":\"tasks-4\",\"name\":\"sub\","
                + "\"params\":{\"processDefinitionId\":5},\"description\":\"\",\"runFlag\":\"NORMAL\","
                + "\"dependence\":{},\"maxRetryTimes\":\"0\",\"retryInterval\":\"1\","
                + "\"timeout\":{\"strategy\":\"\",\"enable\":false},\"taskInstancePriority\":\"MEDIUM\","
                + "\"workerGroup\":\"default\",\"preTasks\":[]}"));

        ObjectNode meta = MAPPER.createObjectNode();
        meta.put("projectName", "projA");
        meta.put("processDefinitionName", "wf");
        meta.put("processDefinitionJson", MAPPER.writeValueAsString(process));
        meta.put("processDefinitionDescription", "imported");
        meta.put("processDefinitionLocations", "{}");
        meta.put("processDefinitionConnects", "[]");
        meta.put("scheduleCrontab", "0 0 1 * * ? *");
        meta.put("scheduleStartTime", "2020-05-01 00:00:00");
        meta.put("scheduleEndTime", "2020-06-01 00:00:00");
        meta.put("scheduleWarningType", "FAILURE");
        meta.put("scheduleWarningGroupId", 3);
        meta.put("scheduleFailureStrategy", "CONTINUE");
        meta.put("scheduleReleaseState", "OFFLINE");
        meta.put("scheduleProcessInstancePriority", "HIGH");
        meta.put("scheduleWorkerGroupName", "default");
        return MAPPER.writeValueAsString(MAPPER.createArrayNode().add(meta));
    }

    @Test
    public void importResolvesDataSourceDependencyAndSubProcessIdsInTheTargetProject() throws Exception {
        Project target = new Project();
        target.setId(20);
        target.setName("projB");
        Mockito.when(projectMapper.queryByName("projB")).thenReturn(target);
        Project source = new Project();
        source.setId(2);
        source.setName("projA");
        Mockito.when(projectMapper.queryByName("projA")).thenReturn(source);
        DataSource dataSource = new DataSource();
        dataSource.setId(3);
        dataSource.setName("mysql-prod");
        Mockito.when(dataSourceMapper.queryDataSourceByName("mysql-prod")).thenReturn(Collections.singletonList(dataSource));
        ProcessDefinition upstream = new ProcessDefinition();
        upstream.setId(46);
        upstream.setName("upstream");
        Mockito.when(processDefineMapper.queryByDefineName(2, "upstream")).thenReturn(upstream);

        ProcessDefinition child = new ProcessDefinition();
        child.setId(5);
        child.setName("child");
        child.setVersion(1);
        child.setProcessDefinitionJson("{\"globalParams\":[],\"tasks\":[{\"type\":\"SHELL\",\"id\":\"tasks-9\","
                + "\"name\":\"inner\",\"params\":{\"resourceList\":[],\"localParams\":[],\"rawScript\":\"echo child\"},"
                + "\"preTasks\":[]}],\"tenantId\":-1,\"timeout\":0}");
        Mockito.when(processDefineMapper.queryByDefineId(5)).thenReturn(child);
        ProcessDefinition copiedChild = new ProcessDefinition();
        copiedChild.setId(77);
        copiedChild.setName("child");
        Mockito.when(processDefineMapper.queryByDefineName(20, "child")).thenReturn(null, copiedChild);
        Mockito.when(processDefineMapper.insert(any(ProcessDefinition.class))).thenAnswer(invocation -> {
            ProcessDefinition inserted = invocation.getArgument(0);
            if (inserted.getName().startsWith("wf")) {
                inserted.setId(10);
            }
            return 1;
        });
        Mockito.when(scheduleMapper.insert(any(Schedule.class))).thenReturn(1);

        MockMultipartFile file = new MockMultipartFile("file", "export.json", "application/json",
                importFile().getBytes(StandardCharsets.UTF_8));
        Map<String, Object> result = processDefinitionService.importProcessDefinition(loginUser, file, "projB");

        Assert.assertEquals(Status.SUCCESS, result.get(Constants.STATUS));
        ArgumentCaptor<ProcessDefinition> inserted = ArgumentCaptor.forClass(ProcessDefinition.class);
        Mockito.verify(processDefineMapper, Mockito.times(2)).insert(inserted.capture());
        ProcessDefinition copy = inserted.getAllValues().get(0);
        Assert.assertEquals("child", copy.getName());
        Assert.assertEquals(20, copy.getProjectId());
        Assert.assertEquals("echo child",
                nested(task(tree(copy.getProcessDefinitionJson()), "inner").get("params")).get("rawScript").asText());
        ProcessDefinition imported = inserted.getAllValues().get(1);
        Assert.assertTrue(imported.getName().startsWith("wf_import_"));
        Assert.assertEquals(20, imported.getProjectId());
        JsonNode json = tree(imported.getProcessDefinitionJson());
        Assert.assertEquals(3, nested(task(json, "sql").get("params")).get("datasource").asInt());
        JsonNode item = nested(task(json, "dep").get("dependence"))
                .get("dependTaskList").get(0).get("dependItemList").get(0);
        Assert.assertEquals(2, item.get("projectId").asInt());
        Assert.assertEquals(46, item.get("definitionId").asInt());
        Assert.assertEquals(77, nested(task(json, "sub").get("params")).get("processDefinitionId").asInt());
        Assert.assertEquals("echo 1", nested(task(json, "shell").get("params")).get("rawScript").asText());

        ArgumentCaptor<Schedule> schedule = ArgumentCaptor.forClass(Schedule.class);
        Mockito.verify(scheduleMapper).insert(schedule.capture());
        Assert.assertEquals(10, schedule.getValue().getProcessDefinitionId());
        Assert.assertEquals("0 0 1 * * ? *", schedule.getValue().getCrontab());
        Assert.assertEquals(WarningType.FAILURE, schedule.getValue().getWarningType());
        Assert.assertEquals(Priority.HIGH, schedule.getValue().getProcessInstancePriority());
    }

    @Test
    public void importRejectsAnEmptyFile() {
        MockMultipartFile file = new MockMultipartFile("file", "export.json", "application/json",
                "[]".getBytes(StandardCharsets.UTF_8));
        Map<String, Object> result = processDefinitionService.importProcessDefinition(loginUser, file, "projB");
        Assert.assertEquals(Status.DATA_IS_NULL, result.get(Constants.STATUS));
    }

    @Test
    public void treeViewReportsTheSubProcessOfASubProcessTaskInstance() throws Exception {
        ProcessDefinition definition = new ProcessDefinition();
        definition.setId(1);
        definition.setProcessDefinitionJson("{\"globalParams\":[],\"tasks\":[{\"type\":\"SUB_PROCESS\","
                + "\"id\":\"tasks-1\",\"name\":\"sub\",\"params\":{\"processDefinitionId\":5},\"preTasks\":[]}],"
                + "\"tenantId\":-1,\"timeout\":0}");
        Mockito.when(processDefineMapper.selectById(1)).thenReturn(definition);
        ProcessInstance instance = new ProcessInstance();
        instance.setId(100);
        instance.setName("run");
        instance.setState(ExecutionStatus.SUCCESS);
        instance.setStartTime(new Date(1590000000000L));
        instance.setEndTime(new Date(1590000060000L));
        Mockito.when(processInstanceMapper.queryByProcessDefineId(eq(1), anyInt()))
                .thenReturn(Collections.singletonList(instance));
        TaskInstance taskInstance = new TaskInstance();
        taskInstance.setId(200);
        taskInstance.setName("sub");
        taskInstance.setTaskType("SUB_PROCESS");
        taskInstance.setState(ExecutionStatus.SUCCESS);
        taskInstance.setStartTime(new Date(1590000000000L));
        taskInstance.setEndTime(new Date(1590000030000L));
        taskInstance.setTaskJson("{\"id\":\"tasks-1\",\"name\":\"sub\",\"type\":\"SUB_PROCESS\","
                + "\"params\":{\"processDefinitionId\":5},\"preTasks\":[]}");
        Mockito.when(taskInstanceMapper.queryByInstanceIdAndName(100, "sub")).thenReturn(taskInstance);

        Map<String, Object> result = processDefinitionService.viewTree(1, 1);

        Assert.assertEquals(Status.SUCCESS, result.get(Constants.STATUS));
        TreeViewDto root = (TreeViewDto) result.get(Constants.DATA_LIST);
        List<TreeViewDto> children = root.getChildren();
        Assert.assertEquals(1, children.size());
        Assert.assertEquals("sub", children.get(0).getName());
        Assert.assertEquals(5, children.get(0).getInstances().get(0).getSubflowId());
    }
}
