using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Windows.Media.Imaging;
using System.Net.Http;
using System.Text;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;

partial class Client {
    public class Choice {
        public string name, model, selection;
        public bool functions, vision, desktop;
        public string Label { get {
            string mode=name=="mock"?"本机模拟":!functions?"仅聊天":desktop?"Agent + 桌面":"Agent";
            return mode + "  ·  " + model.Split('/').Last() + "  (" + name + ")";
        }}
    }
    class DesktopPlan {
        public string target, action, text, nonce, destination, preview;
        public bool sensitive;
        public int count;
    }
    class StepEvent {
        public int seq;
        public string name, status, outcome;
    }
    class Run {
        public string id, status, phase, reply, reason, proposal, review;
        public string[] tools, receipts;
        public int rounds;
        public DesktopPlan desktop;
        public StepEvent[] events;
    }
    readonly Dictionary<string,string> chosen = new Dictionary<string,string>();
    ComboBox choices;
    string activeRun, approval;
    bool accepting;
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    static extern bool AllowSetForegroundWindow(int processId);

    void AddApplication(){
        var pick=new Microsoft.Win32.OpenFileDialog{Filter="本地 Windows 应用|*.exe",Multiselect=false,CheckFileExists=true};
        if(pick.ShowDialog(w)!=true)return;
        string path=pick.FileName, key=Path.GetFileNameWithoutExtension(path);
        if(path.StartsWith(@"\\") || key.Length>80 || !path.EndsWith(".exe",StringComparison.OrdinalIgnoreCase)){
            notice.Text="请选择本机应用程序。";return;
        }
        try {
            const string file=@"state\applications.json";
            var saved=File.Exists(file)?json.Deserialize<Dictionary<string,string>>(File.ReadAllText(file)):new Dictionary<string,string>();
            saved[key]=path;
            string temp=file+".new";
            File.WriteAllText(temp,json.Serialize(saved),new UTF8Encoding(false));
            if(File.Exists(file))File.Replace(temp,file,null);else File.Move(temp,file);
            notice.Text="已添加 "+key+"。可直接说「打开 "+key+"」。";
        } catch(Exception){notice.Text="未能保存应用，请检查 state 目录。";}
    }
    void InitAgent(){
        Get<Button>("AddApp").Click+=(s,e)=>AddApplication();
        choices=Get<ComboBox>("ChatModel");
        choices.SelectionChanged+=(s,e)=>{
            var item=choices.SelectedItem as Choice;
            if(item==null)return;
            chosen[thread]=item.name;
            notice.Text=item.name=="mock"?"本机模拟，不调用在线模型。":
                (!item.functions?"此模型仅支持聊天；执行任务请改选 Agent 模型。":"");
            SyncVision(item);
        };
        Get<Button>("ReloadModels").Click+=async(s,e)=>{
            LockChat(true);
            try { LoadModels(await Read()); await LoadChoices(); }
            catch(Exception){notice.Text="刷新失败，请检查本机服务。";}
            finally {LockChat(false);}
        };
        Get<Button>("CancelRun").Click+=async(s,e)=>{
            string id=activeRun;
            if(id==null)return;
            try {using(var r=await http.PostAsync(url+"/api/tasks/"+id+"/cancel",null))r.EnsureSuccessStatusCode();}
            catch(Exception){notice.Text="请检查任务状态。桌面操作可按 Ctrl+Alt+F11 停止。";}
        };
        Get<Button>("Accept").Click+=async(s,e)=>{
            if(accepting || approval==null || activeRun==null)return;
            string path=approval, id=activeRun;
            accepting=true;
            Get<Button>("Accept").IsEnabled=false;
            try {
                if(path.StartsWith("/api/agent/"))AllowSetForegroundWindow(server.Id);
                using(var r=await http.PostAsync(url+path,null)){
                    r.EnsureSuccessStatusCode();
                    if(path.StartsWith("/api/confirm/")){
                        var receipt=json.Deserialize<Dictionary<string,object>>(await r.Content.ReadAsStringAsync());
                        if(receipt.ContainsKey("filename") && receipt.ContainsKey("text")){
                            var dialog=new Microsoft.Win32.SaveFileDialog{Filter="文本文件|*.txt",FileName=(string)receipt["filename"]};
                            if(dialog.ShowDialog(w)==true)System.IO.File.WriteAllText(dialog.FileName,(string)receipt["text"]);
                        }
                    }
                }
            } catch(Exception){if(activeRun==id)notice.Text="确认未完成，请核对任务状态。";}
            finally {accepting=false;Get<Button>("Accept").IsEnabled=true;}
        };
    }
    void SyncVision(Choice choice) {
        if(choice==null || !choice.desktop)return;
        foreach(KeyValuePair<string,string> pair in model.Items)
            if(pair.Value==choice.name){model.SelectedItem=pair;break;}
    }
    void RestoreChoice() {
        string name;
        if(!chosen.TryGetValue(thread,out name))return;
        foreach(Choice item in choices.Items)
            if(item.name==name){choices.SelectedItem=item;break;}
    }
    async Task LoadChoices(){
        var items=json.Deserialize<Choice[]>(await http.GetStringAsync(url+"/api/agent/models"));
        choices.ItemsSource=items;RestoreChoice();
        if(choices.SelectedIndex<0 && items.Length>0)choices.SelectedIndex=0;
        SyncVision(choices.SelectedItem as Choice);
    }
    static string ToolTitle(string name){
        switch(name){
            case "desktop_action":return "桌面协作";
            case "computer_files":return "文件管理";
            case "computer_apps":return "应用启动器";
            case "computer_screen":return "查看屏幕";
            case "memory_search":return "搜索记忆";
            case "memory_add":return "添加记忆";
            case "memory_edit":return "修改记忆";
            case "task_step":return "更新计划";
            case "remind":return "设置提醒";
            case "file_create":return "生成文件";
            case "search":return "搜索";
            case "weather":return "天气";
            case "web_read":return "阅读网页";
            default:return name;
        }
    }
    string PlanText(DesktopPlan p){
        if(p.target=="computer")return p.text+(String.IsNullOrEmpty(p.destination)?"":"\n接收方  "+p.destination);
        string targetName=p.target=="pad"?"OpenFish 临时便签":p.target=="window"?"你选中的应用":"经典记事本";
        string verb=p.action=="fill"?"填写："+p.text:p.action=="observe"?"查看选区":p.action=="click"?"点击空白框":
            (p.action=="scroll_up"?"上滚":"下滚")+p.count+" 格";
        return targetName+" · "+verb+(p.target=="pad" && p.action=="fill"?" · 本机写入并核对":"\n选区截图 → "+p.destination);
    }
    static bool ReadExistingDraft(DesktopPlan p){
        return p.target=="pad" && p.action=="observe";
    }
    Window reviewWindow;
    string reviewKey, resolvedReview;
    bool reviewResolved;
    void CloseReview(){
        if(reviewWindow==null)return;
        reviewResolved=true;
        reviewWindow.Close();
        reviewWindow=null; reviewKey=null;
    }
    void ShowReview(string path, string details, DesktopPlan plan){
        if(reviewKey==path || resolvedReview==path)return;
        CloseReview();
        reviewResolved=false; reviewKey=path;
        var dialog=new Window{Title="OpenFish · 授权请求",Owner=w,Width=550,SizeToContent=SizeToContent.Height,
            MaxHeight=SystemParameters.WorkArea.Height-40,WindowStartupLocation=WindowStartupLocation.CenterOwner,
            ResizeMode=ResizeMode.CanResize,ShowInTaskbar=false};
        var outer=new StackPanel{Margin=new Thickness(22)};
        outer.Children.Add(new TextBlock{Text="是否允许这项操作？",FontSize=19,FontWeight=FontWeights.SemiBold,Margin=new Thickness(0,0,0,12)});
        outer.Children.Add(new TextBlock{Text=details,TextWrapping=TextWrapping.Wrap,MaxHeight=180});
        if(plan!=null && !String.IsNullOrEmpty(plan.preview)){
            var bitmap=new BitmapImage();
            using(var stream=new MemoryStream(Convert.FromBase64String(plan.preview))){
                bitmap.BeginInit();bitmap.CacheOption=BitmapCacheOption.OnLoad;bitmap.StreamSource=stream;bitmap.EndInit();bitmap.Freeze();
            }
            outer.Children.Add(new Image{Source=bitmap,MaxHeight=270,Stretch=System.Windows.Media.Stretch.Uniform,Margin=new Thickness(0,12,0,0)});
        }
        var buttons=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right,Margin=new Thickness(0,18,0,0)};
        var deny=new Button{Content="拒绝",Padding=new Thickness(18,8,18,8),Margin=new Thickness(0,0,10,0)};
        var allow=new Button{Content="允许",Padding=new Thickness(18,8,18,8)};
        buttons.Children.Add(deny);buttons.Children.Add(allow);outer.Children.Add(buttons);
        dialog.Content=new ScrollViewer{Content=outer,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
        reviewWindow=dialog;
        deny.Click+=async(s,e)=>{resolvedReview=path;reviewResolved=true;CloseReview();await RejectRun();};
        allow.Click+=(s,e)=>{resolvedReview=path;reviewResolved=true;CloseReview();Get<Button>("Accept").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));};
        dialog.Closed+=async(s,e)=>{if(!reviewResolved){resolvedReview=path;reviewResolved=true;reviewWindow=null;reviewKey=null;await RejectRun();}};
        dialog.Show();
    }
    async Task RejectRun(){
        string id=activeRun;
        if(id==null)return;
        try {using(var r=await http.PostAsync(url+"/api/tasks/"+id+"/cancel",null))r.EnsureSuccessStatusCode();}
        catch(Exception){notice.Text="拒绝请求失败，请检查任务状态。";}
    }
    string previewNonce;
    void PreviewScreen(DesktopPlan plan){
        var image=Get<Image>("ScreenPreview");
        if(plan==null || String.IsNullOrEmpty(plan.preview)){
            previewNonce=null;image.Source=null;image.Visibility=Visibility.Collapsed;return;
        }
        if(previewNonce==plan.nonce)return;
        var picture=new BitmapImage();
        using(var stream=new MemoryStream(Convert.FromBase64String(plan.preview))){
            picture.BeginInit();picture.CacheOption=BitmapCacheOption.OnLoad;
            picture.StreamSource=stream;picture.EndInit();picture.Freeze();
        }
        previewNonce=plan.nonce;
        image.Source=picture; image.Visibility=Visibility.Visible;
    }
    void Progress(Run r){
        PreviewScreen(r.desktop);
        string title="正在处理", details=String.Join(" → ",r.tools.Select(ToolTitle));
        string next=null;
        if(r.desktop!=null){
            title="正在执行桌面操作"; details=PlanText(r.desktop);
            if(r.desktop.sensitive){
                title=String.IsNullOrEmpty(r.desktop.destination)?"请核对这项操作":"请核对将分享的内容";
                next="/api/agent/"+r.id+"/approve/"+r.desktop.nonce;
            } else if(ReadExistingDraft(r.desktop)){
                title="允许读取已有便签并分享选区？";
                next="/api/agent/"+r.id+"/prepare/"+r.desktop.nonce;
            }
        } else if(r.status=="waiting" && r.proposal!=null){
            title="请核对这项更改";details=r.review;
            next="/api/confirm/"+r.proposal;
        } else if(r.phase!=null){
            title="桌面协作";
            details=r.phase=="refocus"?"请点入便签并移开遮挡。":
                r.phase=="select_window"?"点入目标，指向控件并按 Ctrl+Alt+F6 选定。选区截图将交给所选模型。":
                r.phase=="thinking"?"模型正在查看选区…":"正在检查并执行当前操作…";
        } else if(r.receipts!=null && r.receipts.Length>0)details="✓ "+r.receipts.Last()+"  ·  正在继续…";
        else if(details=="")details="正在处理消息…";
        approval=next;
        Get<Button>("Accept").Visibility=Visibility.Collapsed;
        if(next!=null)ShowReview(next,details,r.desktop);else CloseReview();
        Get<Button>("Accept").Content=r.desktop==null?"确认更改":!String.IsNullOrEmpty(r.desktop.destination)?"允许分享":"确认执行";
        Get<Button>("CancelRun").Content=next==null?"停止任务":"拒绝并停止";
        Get<TextBlock>("Progress").Text=title;
        Get<TextBlock>("Details").Text=details;
    }
    async Task Track(string id){
        activeRun=id; approval=null;resolvedReview=null;
        Get<Button>("Accept").Visibility=Visibility.Collapsed;
        Get<Button>("Send").Visibility=Visibility.Collapsed;
        Get<TextBlock>("Progress").Text="正在开始";
        Get<TextBlock>("Details").Text="";
        Get<Border>("RunBar").Visibility=Visibility.Visible;
        int errors=0;
        string prepared=null;
        var displayed=new Dictionary<int,string>();
        while(!closing){
            Run run;
            try {
                run=json.Deserialize<Run>(await http.GetStringAsync(url+"/api/agent/"+id));
                errors=0;
            } catch(HttpRequestException){if(++errors>3)throw;run=null;}
            if(run==null){await Task.Delay(800);continue;}
            if(run.events!=null)foreach(var step in run.events){
                string prior;
                if(displayed.TryGetValue(step.seq,out prior) && prior==step.status)continue;
                displayed[step.seq]=step.status;
                string label=ToolTitle(step.name);
                if(step.status=="started")Line("tool","正在"+label+"…",null);
                else if(step.status=="ok" || step.status=="confirmed")
                    Line("tool",String.IsNullOrWhiteSpace(step.outcome)?label+"已完成":step.outcome,null);
                else if(step.status=="error")Line("tool",label+"未完成，正在处理结果。",null);
            }
            if(run.status!="running" && run.status!="waiting"){
                CloseReview();
                if(run.status=="completed"){
                    Line("assistant",run.reply,null);
                    notice.Text="";
                } else {
                    string why=run.reason??"";
                    if(run.status=="expired" || why.Contains("deadline") || why.Contains("Approval expired"))
                        why="授权等待超时，任务已停止。";
                    else if(why.Contains("budget"))why="本地预算不足，请检查工作台用量。";
                    else if(why.Contains("No provider"))why="模型未响应，请检查配置或切换模型。";
                    else if(why.Contains("Unsupported desktop scope") || why.Contains("Private credential"))why="无法执行此操作。请使用不含凭据的单行普通草稿，最多 60 字。";
                    else if(why.Contains("Desktop stopped: timeout"))why="等待选窗或操作超时。";
                    else if(why.Contains("Desktop stopped: model"))why="模型未能完成选区操作。";
                    else if(why.Contains("Desktop stopped"))why="桌面操作已中止，请检查目标窗口或控件。";
                    string message=run.status=="cancelled"?"任务已停止。":why.Contains("授权等待超时")?why:"任务停止："+why;
                    if(run.receipts!=null && run.receipts.Length!=0)
                        message+="\n以下步骤已完成，无需重复操作。\n· "+String.Join("\n· ",run.receipts);
                    Line("assistant",message,null);
                }
                return;
            }
            Progress(run);
            if(run.desktop!=null && !run.desktop.sensitive && !ReadExistingDraft(run.desktop) && prepared!=run.desktop.nonce){
                if(server.HasExited || run.id!=id)throw new System.IO.IOException();
                prepared=run.desktop.nonce;
                AllowSetForegroundWindow(server.Id);
                using(var res=await http.PostAsync(url+"/api/agent/"+id+"/prepare/"+prepared,null)){
                    if((int)res.StatusCode!=409)res.EnsureSuccessStatusCode();
                }
            }
            await Task.Delay(300);
        }
    }
    async Task Send(){
        var choice=choices.SelectedItem as Choice;
        if(choice==null || loading)return;
        bool image=photo!=null;
        string text=input.Text.Trim();
        if(text=="" && !image)return;
        if(text=="")text="请描述这张图片";
        if(image && !choice.vision){notice.Text="当前模型不支持图片，请切换视觉模型。";return;}
        if(choice.name!="mock" && System.Text.RegularExpressions.Regex.IsMatch(text,
            @"(?i)(?:\b(?:sk|ms|ghp|github_pat)[_-][a-z0-9_-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:password|api[ _-]?key|secret|token|密码|密钥|口令)\s*[:=：]\s*\S{6,})")){
            if(MessageBox.Show(w,"内容疑似包含密钥或密码。发送会将这条消息交给 "+choice.model+
                "，并保留在本机聊天记录中。建议先去掉敏感信息。仍要发送吗？","检查敏感信息",
                MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No)!=MessageBoxResult.Yes)return;
        }
        LockChat(true);notice.Text="正在提交…";
        try {
            if(server.HasExited)throw new System.IO.IOException();
            var payload=new{text=text,thread=thread,model=choice.name,selection=choice.selection,
                            image=image?Convert.ToBase64String(photo):""};
            string id;
            using(var body=new StringContent(json.Serialize(payload),Encoding.UTF8,"application/json"))
            using(var r=await http.PostAsync(url+"/api/agent",body)){
                if(!r.IsSuccessStatusCode){
                    notice.Text=(int)r.StatusCode==422?"请检查消息、图片或本机凭据，草稿已保留。":(int)r.StatusCode==409?"模型已变更，请点击右上角 ↻ 刷新。":"提交失败（"+(int)r.StatusCode+"），草稿已保留。";
                    return;
                }
                id=json.Deserialize<Run>(await r.Content.ReadAsStringAsync()).id;
            }
            Line("user",text,Get<Image>("Photo").Source);
            input.Clear();ClearImage();notice.Text="";
            await Track(id);
            if(!closing)await Index(false);
        } catch(Exception){notice.Text="连接中断，请检查任务记录，避免重复执行。";}
        finally {
            CloseReview();PreviewScreen(null);activeRun=approval=null;Get<Border>("RunBar").Visibility=Visibility.Collapsed;
            Get<Button>("Send").Visibility=Visibility.Visible;LockChat(false);input.Focus();
        }
    }
}
