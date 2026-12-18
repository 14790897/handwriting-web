<template>
    <div id='text_file_select' class="d-flex justify-content-between">
        <label class="text-field-label" for="textArea">{{ $t('message.text') }}:</label>
        <textarea id="textArea" class="form-control" v-model="text" data-testid="text-input" @input="handleManualInput"
            :aria-label="$t('message.text')" :placeholder="$t('message.enterText')"></textarea>

        <label for="textFileInput">{{ $t('message.orUploadDocument') }}:</label>
        <div class="file_select_container">
            <button @click="triggerTextFileInput" data-testid="text-file-btn">{{ $t('message.chooseFile') }}</button>
            <span class="border p-2 text-primary " v-if="selectedTextFileName"
                data-testid="text-file-name">{{ selectedTextFileName }}</span>
            <label>
                <input type="file" ref="textFileInput" @change="uploadFile" id="textFileInput" data-testid="text-file-input"
                    accept=".doc,.docx,.pdf,.txt,.rtf" style="display: none;" />
            </label>
        </div>
        <div v-if="uploadError" class="upload-error" role="alert" data-testid="text-upload-error">
            {{ uploadError }}
        </div>

        <div v-if="isLoading" class="loader">{{ $t('message.loading') }}...</div>
    </div>
</template>


<script>
// 2026-12-18：上传请求编号放在模块级，切换布局重建组件后仍以最新一次选择为准
let latestUploadRequestId = 0;

export default {
    name: 'TextInput',
    emits: ['childEvent', 'manual-input'],

    data() {
        return {
            text: '',
            isLoading: false,
            selectedTextFileName: '',
            uploadError: '',
        }
    },
    //当输入框的值发生变化时，通知HomeView更新text_handwriting 7.4
    watch: {
        text: function (val) {
            this.$emit('childEvent', val);
        }
    },
    created() {
        const localStorageItems = ['selectedTextFileName','text']
        localStorageItems.forEach(item => {
            const value = localStorage.getItem(item);
            if (value !== null && value !== "undefined") {
                this[item] = JSON.parse(value);
            } else {
                console.log('localstorage缺失item:' + item)
            }
        });
    },
    methods: {
        handleManualInput() {
            this.$emit('manual-input');
        },
        replaceText(value) {
            this.text = typeof value === 'string' ? value : '';
            try {
                localStorage.setItem('text', JSON.stringify(this.text));
            } catch (error) {
                console.error('保存正文到本地存储失败:', error);
            }
        },
        uploadFile(e) {
            let file = e.target.files[0];
            if (!file) return;
            const requestId = ++latestUploadRequestId;
            this.uploadError = '';

            let formData = new FormData();

            formData.append('file', file);  // 'file' 是你在服务器端获取文件数据时的 key
            this.isLoading = true;
            this.$http.post(
                '/api/textfileprocess',
                formData, {

                headers: {
                    'Content-Type': 'multipart/form-data'
                }
            })
                .then(response => {
                    // 2026-12-18：只有最新一次上传才能提交结果，旧请求晚到不能覆盖新选择
                    if (requestId !== latestUploadRequestId) return;
                    const acceptedText = response.data.text;
                    const acceptedFileName = file.name;
                    // 2026-12-18：上传被接受后才更新并持久化文件名，避免失败时文件名与旧正文错配
                    this.selectedTextFileName = acceptedFileName;
                    this.text = acceptedText;
                    this.uploadError = '';
                    this.persistAcceptedUpload(acceptedText, acceptedFileName);
                    //通知HomeView更新text 7.3, 但是如果直接输入文字，这里不会通知父组件7.4
                    this.$emit('childEvent', this.text);
                    // 2026-12-18：上传被接受后才清空书信排版撤销备份，失败的上传不改动现有状态
                    this.$emit('manual-input');
                    // 切换新旧版布局会重建本组件：上传途中被重建时上面的 $emit 会被 Vue 丢弃
                    //（实例已卸载），所以再广播一次，把新正文和新文件名一起交给当前活着的输入框
                    window.dispatchEvent(new CustomEvent('handwriting-text-loaded', {
                        detail: { text: acceptedText, fileName: acceptedFileName }
                    }));
                    this.isLoading = false;
                })
                .catch(error => {
                    // 2026-12-18：旧请求的失败也不得改动当前上传状态、提示或文件选择器
                    if (requestId !== latestUploadRequestId) return;
                    console.error(error);
                    this.uploadError = this.getUploadErrorMessage(error);
                    this.isLoading = false;
                    if (this.$refs.textFileInput) {
                        this.$refs.textFileInput.value = '';
                    }
                });
        },
        persistAcceptedUpload(text, fileName) {
            // 2026-12-18：本地存储写满或失败时回滚两个键，仍继续完成界面交接
            let previousText = null;
            let previousFileName = null;
            try {
                previousText = localStorage.getItem('text');
                previousFileName = localStorage.getItem('selectedTextFileName');
                localStorage.setItem('text', JSON.stringify(text));
                localStorage.setItem('selectedTextFileName', JSON.stringify(fileName));
            } catch (error) {
                console.error('保存上传结果到本地存储失败:', error);
                try {
                    if (previousText === null) localStorage.removeItem('text');
                    else localStorage.setItem('text', previousText);
                    if (previousFileName === null) localStorage.removeItem('selectedTextFileName');
                    else localStorage.setItem('selectedTextFileName', previousFileName);
                } catch (rollbackError) {
                    console.error('恢复本地存储失败:', rollbackError);
                }
            }
        },
        getUploadErrorMessage(error) {
            const response = error && error.response;
            const status = response && response.status;
            const data = response && response.data;
            const detail = typeof data === 'string'
                ? data
                : (data && typeof data.error === 'string' ? data.error : '');
            if (status === 400 && /too deep|nesting/i.test(detail)) {
                return this.$t('message.textUploadTooDeep');
            }
            if (status === 413 || /too large|too complex/i.test(detail)) {
                return this.$t('message.textUploadTooLarge');
            }
            return this.$t('message.textUploadFailed');
        },
        triggerTextFileInput() {
            this.$refs.textFileInput.click();
        },
    },

}
</script>

<style scoped>
#text_file_select {
    position: relative;
    /* 设置父元素为相对定位 */
    display: flex;
    flex-direction: column;
    gap: 10px;
    max-width: 400px;
    margin: auto;
}


#text_file_select label {
    font-size: 1.1rem;
    font-weight: 500;
}

#text_file_select span {
    display: block;
    margin-left: 10px;
    margin-top: 5px;
    font-size: 0.9rem;
    color: #444;
}

.file_select_container {
    display: flex;
    /* gap: 10px; */
    align-items: center;
}

.file_select_container button {
    padding: 10px 10px;
    font-size: 0.9rem;
    color: white;
    background-color: #4285f4;
    border: none;
    border-radius: 5px;
    cursor: pointer;
}

.file_select_container button:disabled {
    background-color: grey;
}

.file_select_container span{
    font-size: 0.9rem;
}

.upload-error {
    color: #dc3545;
    font-size: 0.9rem;
    line-height: 1.45;
}

.loader {
    border: 16px solid #f3f3f3;
    /* Light grey */
    border-top: 16px solid #3498db;
    /* Blue */
    border-radius: 50%;
    width: 120px;
    height: 120px;
    animation: spin 2s linear infinite;
    position: absolute;
    /* 设置动画为绝对定位 */
    top: 50%;
    /* 将动画定位在父元素的中心 */
    left: 50%;
    transform: translate(-50%, -50%);
    /* 用 transform 属性将动画元素的中心对准父元素的中心 */
}

@keyframes spin {
    0% {
        transform: rotate(0deg);
    }

    100% {
        transform: rotate(360deg);
    }
}
</style >
