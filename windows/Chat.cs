using System;
using System.Collections.Generic;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Microsoft.Win32;

partial class Client {
    class Conversation {
        public string thread {get;set;}
        public string title {get;set;}
    }
    class Turn {
        public string role {get;set;}
        public string body {get;set;}
        public string reply {get;set;}
    }
    class ThreadIndex {
        public string model {get;set;}
        public Conversation[] items {get;set;}
    }

    string thread=Guid.NewGuid().ToString("N");
    TextBox input;
    ListBox threads;
    TextBlock notice;
    byte[] photo;
    bool toolMode, loading, ready;
    Visibility Show(bool yes) { return yes ? Visibility.Visible : Visibility.Collapsed; }
    void InitChat() {
        threads=Get<ListBox>("Threads"); input=Get<TextBox>("Input");
        notice=Get<TextBlock>("ChatStatus");
        Get<Button>("Tool").Click+=(s,e)=>SetTool(!toolMode);
        Get<Button>("New").Click+=(s,e)=>NewThread();
        Get<Button>("Upload").Click+=(s,e)=>ChooseImage();
        Get<Button>("Remove").Click+=(s,e)=>ClearImage();
        Get<Button>("Send").Click+=async(s,e)=>await Send();
        input.TextChanged+=(s,e)=>Get<TextBlock>("Placeholder").Visibility=Show(input.Text.Length==0);
        input.PreviewKeyDown+=async(s,e)=>{
            if(e.Key==Key.Enter && Keyboard.Modifiers==ModifierKeys.None) {
                e.Handled=true;
                if(!loading && ready)await Send();
            }
        };
        threads.SelectionChanged+=async(s,e)=>{
            var item=threads.SelectedItem as Conversation;
            if(!loading && item!=null && item.thread!=thread)await Open(item);
        };
        InitAgent();SetTool(false);LockChat(true);
    }
    void SetTool(bool yes) {
        toolMode=yes;
        Get<ScrollViewer>("ToolPane").Visibility=Show(yes);
        Get<StackPanel>("Entry").Visibility=Show(yes && action.SelectedIndex==0);
        Get<StackPanel>("ChatEntry").Visibility=Show(!yes);
        Get<Button>("Upload").Visibility=Get<Button>("Send").Visibility=Show(!yes);
        Get<Button>("Tool").Content=yes?"返回聊天":"桌面协作";
        start.Visibility=Show(yes && taskId==null);
        if(!yes)input.Focus();
    }
    void LockChat(bool yes) {
        loading=yes;
        foreach(string id in new[]{"Send","Upload","Remove","Tool","AddApp","New","Threads","Input","ChatModel","ReloadModels"})
            Get<FrameworkElement>(id).IsEnabled=!yes;
    }
    void Reset(string id,string title) {
        thread=id;RestoreChoice();Get<TextBlock>("Topic").Text=title;
        Get<StackPanel>("Messages").Children.Clear();
        Get<StackPanel>("Welcome").Visibility=Visibility.Visible;
        notice.Text="";input.Clear();ClearImage();SetTool(false);
    }
    void NewThread() {
        threads.SelectedIndex=-1;
        Reset(Guid.NewGuid().ToString("N"),"新对话");
    }
    async Task Index(bool initial) {
        var d=json.Deserialize<ThreadIndex>(await http.GetStringAsync(url+"/api/threads"));
        if(initial)await LoadChoices();
        threads.ItemsSource=d.items;
        foreach(var item in d.items) if(item.thread==thread || initial){
            threads.SelectedItem=item; Get<TextBlock>("Topic").Text=item.title;
            if(initial)await Open(item);
            break;
        }
    }
    async Task Open(Conversation item) {
        LockChat(true);
        try {
            var rows=json.Deserialize<Turn[]>(await http.GetStringAsync(url+"/api/history?thread="+item.thread));
            Reset(item.thread,item.title);
            foreach(var r in rows)if(r.role!="tool" && !String.IsNullOrWhiteSpace(r.body))
                Line(r.role,r.body,null);
        } catch(Exception){notice.Text="未能读取会话，请重试。";}
        finally {LockChat(false);}
    }
    void Line(string role,string value,ImageSource pic) {
        Get<StackPanel>("Welcome").Visibility=Visibility.Collapsed;
        bool mine=role=="user";
        var panel=new StackPanel();
        if(pic!=null)panel.Children.Add(new Image{Source=pic,MaxHeight=155,MaxWidth=280,HorizontalAlignment=HorizontalAlignment.Right});
        if(!mine)panel.Children.Add(new TextBlock{Text=role=="tool"?"桌面协作":"OpenFish",FontWeight=FontWeights.SemiBold,
            Foreground=new SolidColorBrush(Color.FromRgb(21,90,165)),Margin=new Thickness(0,0,0,5)});
        panel.Children.Add(new TextBox{Text=value, IsReadOnly=true,TextWrapping=TextWrapping.Wrap,FontSize=15,
            Background=Brushes.Transparent,BorderThickness=new Thickness(0),Foreground=new SolidColorBrush(Color.FromRgb(25,45,69))});
        Get<StackPanel>("Messages").Children.Add(new Border{Child=panel,CornerRadius=new CornerRadius(13),
            Background=mine?new SolidColorBrush(Color.FromRgb(230,242,255)):Brushes.Transparent,
            HorizontalAlignment=mine?HorizontalAlignment.Right:HorizontalAlignment.Stretch,
            Padding=new Thickness(13,10,13,10), Margin=new Thickness(mine?48:0,6,mine?0:16,6)});
        Get<ScrollViewer>("History").ScrollToEnd();
    }
    void ClearImage(){
        photo=null;Get<Image>("Photo").Source=null;Get<StackPanel>("Preview").Visibility=Visibility.Collapsed;
    }
    void ChooseImage(){
        var pick=new OpenFileDialog{Filter="图片|*.png;*.jpg;*.jpeg",Multiselect=false};
        if(pick.ShowDialog(w)!=true)return;
        try {
            if(new FileInfo(pick.FileName).Length>20971520)throw new IOException();
            var bitmap=new BitmapImage();
            using(var file=File.OpenRead(pick.FileName)){
                bitmap.BeginInit();bitmap.CacheOption=BitmapCacheOption.OnLoad;
                bitmap.StreamSource=file;bitmap.DecodePixelWidth=768;bitmap.EndInit();bitmap.Freeze();
            }
            BitmapSource scaled=bitmap;
            if(bitmap.PixelHeight>768){
                double scale=768.0/bitmap.PixelHeight;
                scaled=new TransformedBitmap(bitmap,new ScaleTransform(scale,scale));
            }
            using(var bytes=new MemoryStream()){
                var enc=new JpegBitmapEncoder{QualityLevel=82};
                enc.Frames.Add(BitmapFrame.Create(scaled));enc.Save(bytes);
                if(bytes.Length>700000)throw new IOException();
                photo=bytes.ToArray();
            }
            Get<Image>("Photo").Source=scaled;Get<StackPanel>("Preview").Visibility=Visibility.Visible;
            notice.Text="图片将在发送时交给视觉模型，历史中只保留文字。";input.Focus();
        } catch(Exception){ClearImage();notice.Text="请选择 20 MB 以内可读取的 JPG 或 PNG 图片。";}
    }
}
