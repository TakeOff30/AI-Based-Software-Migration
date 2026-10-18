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

import org.apache.dolphinscheduler.api.dto.resources.ResourceComponent;
import org.apache.dolphinscheduler.api.enums.Status;
import org.apache.dolphinscheduler.api.service.ProcessInstanceService;
import org.apache.dolphinscheduler.api.service.ResourcesService;
import org.apache.dolphinscheduler.common.Constants;
import org.apache.dolphinscheduler.common.enums.CommandType;
import org.apache.dolphinscheduler.common.enums.ResourceType;
import org.apache.dolphinscheduler.common.enums.UserType;
import org.apache.dolphinscheduler.common.process.Property;
import org.apache.dolphinscheduler.dao.entity.ProcessInstance;
import org.apache.dolphinscheduler.dao.entity.Resource;
import org.apache.dolphinscheduler.dao.entity.User;
import org.apache.dolphinscheduler.dao.mapper.ProcessInstanceMapper;
import org.apache.dolphinscheduler.dao.mapper.ResourceMapper;
import org.junit.Assert;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.Mockito;
import org.mockito.junit.MockitoJUnitRunner;

import java.util.Arrays;
import java.util.Date;
import java.util.List;
import java.util.Map;

/**
 * Process-instance variables (global and local params parsed from JSON) and the authorized-file tree.
 */
@RunWith(MockitoJUnitRunner.Silent.class)
public class InstanceAndResourceOracleTest {

    @InjectMocks
    private ProcessInstanceService processInstanceService;

    @Mock
    private ProcessInstanceMapper processInstanceMapper;

    @InjectMocks
    private ResourcesService resourcesService;

    @Mock
    private ResourceMapper resourcesMapper;

    @Test
    @SuppressWarnings("unchecked")
    public void viewVariablesResolvesGlobalAndLocalParams() throws Exception {
        ProcessInstance instance = new ProcessInstance();
        instance.setId(1);
        instance.setCommandType(CommandType.START_PROCESS);
        instance.setScheduleTime(new Date(1590969600000L));
        instance.setGlobalParams("[{\"prop\":\"owner\",\"direct\":\"IN\",\"type\":\"VARCHAR\",\"value\":\"dolphin\"},"
                + "{\"prop\":\"label\",\"direct\":\"IN\",\"type\":\"VARCHAR\",\"value\":\"run-${owner}\"}]");
        instance.setProcessInstanceJson("{\"globalParams\":[],\"tasks\":["
                + "{\"type\":\"SHELL\",\"id\":\"tasks-1\",\"name\":\"shell\",\"params\":{\"rawScript\":\"echo 1\","
                + "\"localParams\":[{\"prop\":\"who\",\"direct\":\"IN\",\"type\":\"VARCHAR\",\"value\":\"${owner}\"}],"
                + "\"resourceList\":[]},\"preTasks\":[]},"
                + "{\"type\":\"SHELL\",\"id\":\"tasks-2\",\"name\":\"plain\",\"params\":{\"rawScript\":\"echo 2\","
                + "\"localParams\":[],\"resourceList\":[]},\"preTasks\":[]}"
                + "],\"tenantId\":-1,\"timeout\":0}");
        Mockito.when(processInstanceMapper.queryDetailById(1)).thenReturn(instance);

        Map<String, Object> result = processInstanceService.viewVariables(1);

        Assert.assertEquals(Status.SUCCESS, result.get(Constants.STATUS));
        Map<String, Object> data = (Map<String, Object>) result.get(Constants.DATA_LIST);
        List<Property> globals = (List<Property>) data.get("globalParams");
        Assert.assertEquals(2, globals.size());
        Assert.assertEquals("owner", globals.get(0).getProp());
        Assert.assertEquals("dolphin", globals.get(0).getValue());
        Assert.assertEquals("label", globals.get(1).getProp());
        Map<String, Map<String, Object>> locals = (Map<String, Map<String, Object>>) data.get("localParams");
        Assert.assertEquals(1, locals.size());
        Map<String, Object> shell = locals.get("shell");
        Assert.assertEquals("SHELL", shell.get("taskType"));
        List<Property> shellParams = (List<Property>) shell.get("localParamsList");
        Assert.assertEquals(1, shellParams.size());
        Assert.assertEquals("who", shellParams.get(0).getProp());
    }

    @Test
    @SuppressWarnings("unchecked")
    public void authorizedFileReturnsTheResourceTree() {
        User admin = new User();
        admin.setId(1);
        admin.setUserType(UserType.ADMIN_USER);
        Resource dir = new Resource();
        dir.setId(1);
        dir.setPid(-1);
        dir.setAlias("dir");
        dir.setFullName("/dir");
        dir.setDirectory(true);
        dir.setType(ResourceType.FILE);
        Resource file = new Resource();
        file.setId(2);
        file.setPid(1);
        file.setAlias("run.sh");
        file.setFullName("/dir/run.sh");
        file.setDirectory(false);
        file.setType(ResourceType.FILE);
        Mockito.when(resourcesMapper.queryAuthorizedResourceList(7)).thenReturn(Arrays.asList(dir, file));

        Map<String, Object> result = resourcesService.authorizedFile(admin, 7);

        Assert.assertEquals(Status.SUCCESS, result.get(Constants.STATUS));
        List<ResourceComponent> roots = (List<ResourceComponent>) result.get(Constants.DATA_LIST);
        Assert.assertEquals(1, roots.size());
        Assert.assertEquals("dir", roots.get(0).getName());
        Assert.assertEquals("dir", roots.get(0).getFullName());
        Assert.assertEquals(1, roots.get(0).getChildren().size());
        Assert.assertEquals("run.sh", roots.get(0).getChildren().get(0).getName());
        Assert.assertEquals("dir/run.sh", roots.get(0).getChildren().get(0).getFullName());
    }
}
