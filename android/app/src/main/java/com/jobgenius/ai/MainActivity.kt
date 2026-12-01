package com.jobgenius.ai

import android.content.Context
import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONException
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.UUID

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme {
                var selectedResume by remember { mutableStateOf<Uri?>(null) }
                var jobDescription by remember { mutableStateOf("") }
                var result by remember { mutableStateOf("Choose a PDF or DOCX resume to get started.") }
                var isWorking by remember { mutableStateOf(false) }
                val scope = rememberCoroutineScope()
                val resumePicker = rememberLauncherForActivityResult(
                    contract = ActivityResultContracts.OpenDocument(),
                ) { uri ->
                    selectedResume = uri
                    if (uri != null) {
                        result = "Resume selected. Analyze it or add a job description to compare."
                    }
                }

                Surface(modifier = Modifier.fillMaxSize()) {
                    Column(
                        modifier = Modifier
                            .fillMaxSize()
                            .verticalScroll(rememberScrollState())
                            .padding(24.dp),
                        verticalArrangement = Arrangement.spacedBy(16.dp),
                    ) {
                        Text("JobGenius AI", style = MaterialTheme.typography.headlineMedium)
                        Text(
                            "Private, local rule-based resume feedback. Your file is processed "
                                + "in memory and is not saved by this prototype."
                        )
                        Button(
                            enabled = !isWorking,
                            onClick = {
                                resumePicker.launch(
                                    arrayOf(
                                        "application/pdf",
                                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                    )
                                )
                            },
                        ) {
                            Text("Choose PDF or DOCX resume")
                        }
                        if (selectedResume != null) {
                            Text("Resume selected")
                        }
                        Button(
                            enabled = selectedResume != null && !isWorking,
                            onClick = {
                                val resumeUri = selectedResume ?: return@Button
                                scope.launch {
                                    isWorking = true
                                    result = "Resume analysis in progress..."
                                    result = requestResult {
                                        withContext(Dispatchers.IO) {
                                            BackendClient.analyze(this@MainActivity, resumeUri)
                                        }
                                    }
                                    isWorking = false
                                }
                            },
                        ) {
                            Text("Analyze resume")
                        }
                        OutlinedTextField(
                            value = jobDescription,
                            onValueChange = { jobDescription = it },
                            modifier = Modifier.fillMaxWidth(),
                            label = { Text("Job description") },
                            minLines = 5,
                        )
                        Button(
                            enabled = selectedResume != null
                                && jobDescription.length >= 30
                                && !isWorking,
                            onClick = {
                                val resumeUri = selectedResume ?: return@Button
                                val description = jobDescription
                                scope.launch {
                                    isWorking = true
                                    result = "Job match in progress..."
                                    result = requestResult {
                                        withContext(Dispatchers.IO) {
                                            BackendClient.match(
                                                this@MainActivity,
                                                resumeUri,
                                                description,
                                            )
                                        }
                                    }
                                    isWorking = false
                                }
                            },
                        ) {
                            Text("Match to job")
                        }
                        Text(result, style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
        }
    }
}

private suspend fun requestResult(
    request: suspend () -> String,
): String {
    return try {
        request()
    } catch (error: IOException) {
        "Request failed: ${error.message}"
    } catch (error: JSONException) {
        "The backend returned an invalid response: ${error.message}"
    } catch (error: IllegalArgumentException) {
        "The resume could not be uploaded: ${error.message}"
    }
}

private object BackendClient {
    private const val MAX_RESUME_SIZE_BYTES = 10 * 1024 * 1024

    fun analyze(context: Context, resumeUri: Uri): String =
        upload(context, resumeUri, "/api/v1/resumes/analyze")

    fun match(context: Context, resumeUri: Uri, jobDescription: String): String =
        upload(
            context,
            resumeUri,
            "/api/v1/resumes/match",
            jobDescription,
        )

    private fun upload(
        context: Context,
        resumeUri: Uri,
        path: String,
        jobDescription: String? = null,
    ): String {
        val baseUrl = BuildConfig.API_BASE_URL.trim()
        if (baseUrl.isEmpty()) {
            throw IOException("Set jobgeniusApiBaseUrl to your deployed HTTPS API URL.")
        }
        if (!BuildConfig.DEBUG && !baseUrl.startsWith("https://", ignoreCase = true)) {
            throw IOException("Release builds require an HTTPS API URL.")
        }

        val contentType = context.contentResolver.getType(resumeUri)
            ?: throw IllegalArgumentException("The selected document has no known file type.")
        val fileName = when (contentType) {
            "application/pdf" -> "resume.pdf"
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document" ->
                "resume.docx"
            else -> throw IllegalArgumentException("Choose a PDF or DOCX resume.")
        }
        val fileBytes = context.contentResolver.openInputStream(resumeUri)?.use {
            readLimited(it)
        } ?: throw IOException("Could not read the selected resume.")
        val boundary = "JobGenius-${UUID.randomUUID()}"
        val connection = URL("${baseUrl.trimEnd('/')}$path").openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 15_000
            connection.readTimeout = 60_000
            connection.doOutput = true
            connection.setRequestProperty(
                "Content-Type",
                "multipart/form-data; boundary=$boundary",
            )
            connection.outputStream.use { output ->
                if (jobDescription != null) {
                    output.write(
                        (
                            "--$boundary\r\n"
                                + "Content-Disposition: form-data; name=\"job_description\"\r\n\r\n"
                                + "$jobDescription\r\n"
                            ).toByteArray(Charsets.UTF_8)
                    )
                }
                output.write(
                    (
                        "--$boundary\r\n"
                            + "Content-Disposition: form-data; name=\"file\"; filename=\"$fileName\"\r\n"
                            + "Content-Type: $contentType\r\n\r\n"
                        ).toByteArray(Charsets.UTF_8)
                )
                output.write(fileBytes)
                output.write("\r\n--$boundary--\r\n".toByteArray(Charsets.UTF_8))
            }

            val responseCode = connection.responseCode
            val responseBody = (if (responseCode in 200..299) {
                connection.inputStream
            } else {
                connection.errorStream
            })?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (responseCode !in 200..299) {
                throw IOException("HTTP $responseCode: $responseBody")
            }
            return JSONObject(responseBody).toString(2)
        } finally {
            connection.disconnect()
        }
    }

    private fun readLimited(input: java.io.InputStream): ByteArray {
        val output = ByteArrayOutputStream()
        val buffer = ByteArray(8 * 1024)
        var total = 0
        while (true) {
            val read = input.read(buffer)
            if (read == -1) break
            total += read
            if (total > MAX_RESUME_SIZE_BYTES) {
                throw IllegalArgumentException("Resume files must be 10 MB or smaller.")
            }
            output.write(buffer, 0, read)
        }
        return output.toByteArray()
    }
}
