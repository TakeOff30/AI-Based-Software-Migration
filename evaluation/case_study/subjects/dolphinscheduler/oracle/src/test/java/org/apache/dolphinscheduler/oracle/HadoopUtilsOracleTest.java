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

import org.apache.dolphinscheduler.common.enums.ExecutionStatus;
import org.apache.dolphinscheduler.common.utils.HadoopUtils;
import org.apache.dolphinscheduler.common.utils.HttpUtils;
import org.junit.Assert;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.powermock.api.mockito.PowerMockito;
import org.powermock.core.classloader.annotations.PowerMockIgnore;
import org.powermock.core.classloader.annotations.PrepareForTest;
import org.powermock.modules.junit4.PowerMockRunner;

import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.contains;

/**
 * YARN answers read by HadoopUtils. The HTTP call is stubbed; the parsing of its JSON is what is judged.
 */
@RunWith(PowerMockRunner.class)
@PrepareForTest({HttpUtils.class})
@PowerMockIgnore({"javax.management.*", "javax.xml.*", "org.xml.*", "org.w3c.*", "sun.security.*", "javax.net.*"})
public class HadoopUtilsOracleTest {

    @Test
    public void applicationStatusComesFromTheResourceManagerAnswer() throws Exception {
        PowerMockito.mockStatic(HttpUtils.class);
        PowerMockito.when(HttpUtils.get(anyString()))
                .thenReturn("{\"app\":{\"id\":\"application_1\",\"finalStatus\":\"SUCCEEDED\",\"state\":\"FINISHED\"}}");
        Assert.assertEquals(ExecutionStatus.SUCCESS, HadoopUtils.getInstance().getApplicationStatus("application_1"));

        PowerMockito.when(HttpUtils.get(anyString()))
                .thenReturn("{\"app\":{\"id\":\"application_2\",\"finalStatus\":\"KILLED\"}}");
        Assert.assertEquals(ExecutionStatus.KILL, HadoopUtils.getInstance().getApplicationStatus("application_2"));
    }

    @Test
    public void applicationStatusFallsBackToTheJobHistoryAnswer() throws Exception {
        PowerMockito.mockStatic(HttpUtils.class);
        PowerMockito.when(HttpUtils.get(anyString()))
                .thenReturn(null)
                .thenReturn("{\"job\":{\"id\":\"job_3\",\"state\":\"ACCEPTED\"}}");
        Assert.assertEquals(ExecutionStatus.SUBMITTED_SUCCESS,
                HadoopUtils.getInstance().getApplicationStatus("application_3"));
    }

    @Test
    public void activeResourceManagerIsTheOneReportingActive() {
        PowerMockito.mockStatic(HttpUtils.class);
        PowerMockito.when(HttpUtils.get(contains("rm1")))
                .thenReturn("{\"clusterInfo\":{\"id\":1,\"haState\":\"STANDBY\"}}");
        PowerMockito.when(HttpUtils.get(contains("rm2")))
                .thenReturn("{\"clusterInfo\":{\"id\":2,\"haState\":\"ACTIVE\"}}");
        Assert.assertEquals("http://rm2:8088/ws/v1/cluster/apps/%s",
                HadoopUtils.getAppAddress("http://ds1:8088/ws/v1/cluster/apps/%s", "rm1,rm2"));
    }
}
